"""
Website login over HTTP, end to end - as production runs it.

The schema comes from the real migration chain, and the API's database
connection runs as the web_rw role. The other tests run as the database
superuser, where a query this process isn't allowed to make would still pass;
here it fails, exactly as it would on the server.
"""

import re
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlmodel import Session, create_engine, select

from app.core.config import settings
from app.core.web_cookies import ACCESS_COOKIE, CSRF_HEADER, CSRF_VALUE, REFRESH_COOKIE
from app.db.session import engine, get_session
from app.models.user import User
from app.models.web_auth import WebSignup, naive_now
from app.services import web_auth
from app.services.sync_lock import _redis
from app.webapp import app

BACKEND = Path(__file__).resolve().parent.parent
PASSWORD = "correct horse battery"
CSRF = {CSRF_HEADER: CSRF_VALUE}


def _reset_schema():
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


@pytest.fixture(scope="module")
def migrated():
    _reset_schema()
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(config, "head")
    web_engine = create_engine(settings.database_url, connect_args={"options": "-c timezone=UTC"})

    @event.listens_for(web_engine, "connect")
    def _as_web_rw(dbapi_conn, _record):
        with dbapi_conn.cursor() as cur:
            cur.execute("SET ROLE web_rw")
        dbapi_conn.commit()

    try:
        yield web_engine
    finally:
        web_engine.dispose()
        _reset_schema()


@pytest.fixture
def admin_db(migrated):
    """The superuser's view, for setting up and checking - what the bot's process can do."""
    with engine.begin() as conn:
        tables = conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'")
        ).scalars().all()
        conn.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE"))
    for key in _redis().scan_iter("ratelimit:*"):
        _redis().delete(key)
    with Session(engine) as s:
        yield s


@pytest.fixture
def outbox():
    """Tasks the API queues (emails, the owner's notice), captured instead of sent."""
    with patch("app.routers.web_auth.celery_app.send_task") as sent:
        yield sent


@pytest.fixture
def client(migrated, admin_db, outbox, monkeypatch):
    monkeypatch.setattr(settings, "web_cookie_secure", False)
    monkeypatch.setattr(settings, "miniapp_url", "https://garmin.example")

    def web_rw_session():
        with Session(migrated) as s:
            yield s

    app.dependency_overrides[get_session] = web_rw_session
    yield TestClient(app)
    app.dependency_overrides.clear()


def _emails(outbox):
    return [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == "app.tasks.send_email_task"]


def _token_from(body: str, param: str) -> str:
    return re.search(rf"[?&]{param}=([A-Za-z0-9_\-]+)", body).group(1)


def _register(client, email="dana@example.com", password=PASSWORD, **extra):
    body = {"email": email, "password": password, "display_name": "Dana", "accept_terms": True, **extra}
    return client.post("/api/web/auth/register", json=body, headers=CSRF)


def _member(client, admin_db, outbox, email="dana@example.com"):
    """Registered, verified and approved by the owner. Returns the user id."""
    _register(client, email=email)
    token = _token_from(_emails(outbox)[-1][2], "verify")
    assert client.post("/api/web/auth/verify", json={"token": token}, headers=CSRF).status_code == 200
    signup = admin_db.exec(select(WebSignup).where(WebSignup.email == email)).one()
    return web_auth.decide_signup(admin_db, signup.id, approved=True).user.id


def _login(client, email="dana@example.com", password=PASSWORD):
    return client.post("/api/web/auth/login", json={"email": email, "password": password}, headers=CSRF)


# --- signup --------------------------------------------------------------------

def test_signup_to_dashboard(client, admin_db, outbox):
    """The whole path: register, verify, approval, login, data, logout."""
    assert _register(client).status_code == 202
    [(to, subject, body)] = _emails(outbox)
    assert to == "dana@example.com" and "https://garmin.example/?verify=" in body

    assert client.post("/api/web/auth/verify", json={"token": _token_from(body, "verify")}, headers=CSRF).json() == {
        "status": "pending"
    }
    assert any(c.args[0] == "app.tasks.notify_admin_of_web_signup_task" for c in outbox.call_args_list)
    assert _login(client).status_code == 403  # waiting for the owner

    signup = admin_db.exec(select(WebSignup)).one()
    web_auth.decide_signup(admin_db, signup.id, approved=True)

    assert _login(client).status_code == 200
    me = client.get("/api/web/me").json()
    assert me["email"] == "dana@example.com" and me["display_name"] == "Dana" and me["garmin_linked"] is False
    assert client.get("/api/me").status_code == 200  # the Mini App's own endpoints answer too

    assert client.post("/api/web/auth/logout", headers=CSRF).status_code == 200
    assert client.get("/api/web/me").status_code == 401


def test_the_answer_is_the_same_for_a_known_address(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    outbox.reset_mock()

    response = _register(client)

    assert response.status_code == 202 and response.json() == {"status": "check_email"}
    [(to, subject, body)] = _emails(outbox)
    assert "?verify=" not in body  # told by email instead, to the owner of the address


def test_terms_must_be_accepted(client):
    assert _register(client, accept_terms=False).status_code == 422


def test_a_weak_password_is_refused(client, admin_db):
    response = _register(client, password="short")
    assert response.status_code == 422
    assert admin_db.exec(select(WebSignup)).all() == []


def test_a_bad_verification_link_is_400(client):
    assert client.post("/api/web/auth/verify", json={"token": "nope"}, headers=CSRF).status_code == 400


# --- login ---------------------------------------------------------------------

def test_cookies_are_httponly_and_scoped(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    response = _login(client)

    cookies = {c.split("=", 1)[0]: c.lower() for c in response.headers.get_list("set-cookie")}
    assert "httponly" in cookies[ACCESS_COOKIE] and "path=/api" in cookies[ACCESS_COOKIE]
    assert "samesite=lax" in cookies[ACCESS_COOKIE]
    assert "httponly" in cookies[REFRESH_COOKIE] and "path=/api/web/auth" in cookies[REFRESH_COOKIE]
    assert "samesite=strict" in cookies[REFRESH_COOKIE]
    assert response.json() == {"status": "ok"}  # no token in the body for a script to read


def test_secure_cookies_in_production(client, admin_db, outbox, monkeypatch):
    _member(client, admin_db, outbox)
    monkeypatch.setattr(settings, "web_cookie_secure", True)
    for cookie in _login(client).headers.get_list("set-cookie"):
        assert "secure" in cookie.lower()


def test_wrong_password_and_unknown_email_get_the_same_answer(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    wrong = _login(client, password="wrong password!!")
    unknown = _login(client, email="nobody@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_login_attempts_are_limited_per_email(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    for _ in range(settings.web_login_attempts_per_email):
        assert _login(client, password="wrong password!!").status_code == 401
    # Even the right password is refused once the limit is reached.
    assert _login(client).status_code == 429


def test_signup_emails_to_one_address_are_capped(client, outbox):
    """Each attempt emails the address typed in: a stranger's inbox must not be floodable."""
    for _ in range(settings.web_login_attempts_per_email):
        assert _register(client, email="victim@example.com").status_code == 202
    assert _register(client, email="victim@example.com").status_code == 429
    assert outbox.call_count == settings.web_login_attempts_per_email
    # Another address from the same visitor is still fine.
    assert _register(client, email="someone-else@example.com").status_code == 202


def test_a_successful_login_clears_the_users_own_typos(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    for _ in range(settings.web_login_attempts_per_email - 1):
        _login(client, password="wrong password!!")
    assert _login(client).status_code == 200
    assert _login(client, password="wrong password!!").status_code == 401  # not 429


def test_a_telegram_user_cannot_log_in_without_a_website_password(client, admin_db):
    admin_db.add(User(email="bot@example.com", telegram_chat_id=123, is_active=True))
    admin_db.commit()
    assert _login(client, email="bot@example.com", password="").status_code in (401, 422)


# --- sessions ------------------------------------------------------------------

def test_refresh_gives_new_cookies_and_the_old_refresh_token_dies(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    _login(client)
    old_refresh = client.cookies.get(REFRESH_COOKIE)

    assert client.post("/api/web/auth/refresh", headers=CSRF).status_code == 200
    assert client.cookies.get(REFRESH_COOKIE) != old_refresh

    # Replaying the used token ends the session for both copies.
    thief = TestClient(app)
    thief.cookies.set(REFRESH_COOKIE, old_refresh, path="/api/web/auth")
    assert thief.post("/api/web/auth/refresh", headers=CSRF).status_code == 401
    assert client.get("/api/web/me").status_code == 401


def test_a_failed_refresh_clears_the_cookies(client):
    client.cookies.set(REFRESH_COOKIE, "garbage", path="/api/web/auth")
    response = client.post("/api/web/auth/refresh", headers=CSRF)
    assert response.status_code == 401
    assert any(c.startswith(f"{REFRESH_COOKIE}=") and "max-age=0" in c.lower() for c in response.headers.get_list("set-cookie"))


def test_logout_everywhere_ends_other_browsers_too(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    other = TestClient(app)
    _login(client)
    _login(other)

    assert client.post("/api/web/auth/logout-all", headers=CSRF).status_code == 200
    assert other.get("/api/web/me").status_code == 401


def test_a_deactivated_user_is_out_at_once(client, admin_db, outbox):
    user_id = _member(client, admin_db, outbox)
    _login(client)
    user = admin_db.get(User, user_id)
    user.is_active = False
    admin_db.add(user)
    admin_db.commit()
    assert client.get("/api/web/me").status_code == 403


# --- cross-site requests -------------------------------------------------------

def test_posts_without_the_header_are_refused(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    assert client.post("/api/web/auth/login", json={"email": "dana@example.com", "password": PASSWORD}).status_code == 403
    _login(client)
    # A cookie-authenticated change to data, as a forged form would send it.
    assert client.post("/api/notifications/read", json={}).status_code == 403
    assert client.post("/api/notifications/read", json={}, headers=CSRF).status_code != 403


def test_reads_need_no_header(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    _login(client)
    assert client.get("/api/web/me").status_code == 200


def test_the_miniapp_bearer_token_still_works_without_the_header(client, admin_db):
    from app.core.security import create_miniapp_token

    admin_db.add(User(id=50, telegram_chat_id=999, is_active=True))
    admin_db.commit()
    response = client.get("/api/me", headers={"Authorization": f"Bearer {create_miniapp_token(50)}"})
    assert response.status_code == 200


# --- password reset ------------------------------------------------------------

def test_password_reset_end_to_end(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    _login(client)
    outbox.reset_mock()

    assert client.post("/api/web/auth/password/forgot", json={"email": "dana@example.com"}, headers=CSRF).status_code == 202
    token = _token_from(_emails(outbox)[-1][2], "reset")
    assert client.post(
        "/api/web/auth/password/reset", json={"token": token, "password": "a brand new password"}, headers=CSRF
    ).status_code == 200

    assert client.get("/api/web/me").status_code == 401  # this browser was logged out too
    assert _login(client).status_code == 401
    assert _login(client, password="a brand new password").status_code == 200


def test_forgot_answers_the_same_for_unknown_addresses_and_sends_nothing(client, outbox):
    response = client.post("/api/web/auth/password/forgot", json={"email": "nobody@example.com"}, headers=CSRF)
    assert response.status_code == 202 and response.json() == {"status": "check_email"}
    assert _emails(outbox) == []


def test_reset_refuses_a_weak_password(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    client.post("/api/web/auth/password/forgot", json={"email": "dana@example.com"}, headers=CSRF)
    token = _token_from(_emails(outbox)[-1][2], "reset")
    response = client.post("/api/web/auth/password/reset", json={"token": token, "password": "short"}, headers=CSRF)
    assert response.status_code == 422


def test_the_api_really_connects_as_web_rw(migrated):
    """Guards every test above: they prove nothing if this connection were the superuser."""
    with Session(migrated) as s:
        assert s.exec(text("SELECT current_user")).one()[0] == "web_rw"


# --- one account in both places --------------------------------------------------

def test_a_telegram_member_links_the_website_through_the_bots_link(client, admin_db, outbox):
    user = User(telegram_chat_id=123, is_active=True, terms_accepted_at=naive_now())
    admin_db.add(user)
    admin_db.commit()
    link = web_auth.issue_link_token(admin_db, user.id)

    body = {"token": link, "email": "dana@example.com", "password": PASSWORD, "display_name": "Dana"}
    assert client.post("/api/web/auth/link", json=body, headers=CSRF).status_code == 202
    token = _token_from(_emails(outbox)[-1][2], "verify")
    reply = client.post("/api/web/auth/verify", json={"token": token}, headers=CSRF)

    assert reply.json()["status"] == "linked"
    assert ("app.tasks.notify_user_of_web_login_task",) == outbox.call_args_list[-1].args
    assert outbox.call_args_list[-1].kwargs["args"] == [user.id]
    assert _login(client).status_code == 200
    assert client.get("/api/web/me").json()["user_id"] == user.id  # the same account, as web_rw


def test_the_link_endpoint_says_why_it_refuses(client, admin_db, outbox):
    admin_db.add(User(email="dana@example.com", hashed_password="x", telegram_chat_id=1, is_active=True))
    user = User(telegram_chat_id=2, is_active=True, terms_accepted_at=naive_now())
    admin_db.add(user)
    admin_db.commit()
    body = {"email": "dana@example.com", "password": PASSWORD, "display_name": "Dana"}

    taken = client.post("/api/web/auth/link", json={**body, "token": web_auth.issue_link_token(admin_db, user.id)}, headers=CSRF)
    bad = client.post("/api/web/auth/link", json={**body, "token": "nope"}, headers=CSRF)

    assert taken.status_code == 409 and bad.status_code == 400
    assert "/website" in bad.json()["detail"]


def test_continue_in_telegram(client, admin_db, outbox, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_username", "@garmin_test_bot")
    user_id = _member(client, admin_db, outbox)
    _login(client)

    url = client.post("/api/web/auth/telegram-link", headers=CSRF).json()["url"]
    assert url.startswith("https://t.me/garmin_test_bot?start=w_")
    code = url.split("start=")[1]
    assert web_auth.peek_web_link(admin_db, code).id == user_id

    # Once the account has Telegram, the button simply opens the bot.
    web_auth.accept_web_link(admin_db, code, chat_id=777)
    assert client.post("/api/web/auth/telegram-link", headers=CSRF).json()["url"] == "https://t.me/garmin_test_bot"


def test_continue_in_telegram_needs_a_login(client):
    assert client.post("/api/web/auth/telegram-link", headers=CSRF).status_code == 401


# --- phone notifications ------------------------------------------------------

PUSH_SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/dana-phone",
            "keys": {"p256dh": "B" + "k" * 86, "auth": "a" * 22}}


def _vapid_on(monkeypatch):
    from app.core.vapid_keys import generate
    public_key, private_key = generate()
    monkeypatch.setattr(settings, "vapid_public_key", public_key)
    monkeypatch.setattr(settings, "vapid_private_key", private_key)
    monkeypatch.setattr(settings, "vapid_subject", "mailto:owner@example.com")
    return public_key


def test_push_subscription_round_trip_as_web_rw(client, admin_db, outbox, monkeypatch):
    from app.models.push_subscription import PushSubscription
    public_key = _vapid_on(monkeypatch)
    assert client.get("/api/push/key").json() == {"public_key": public_key}
    user_id = _member(client, admin_db, outbox)
    _login(client)

    assert client.post("/api/push/subscribe", json=PUSH_SUB, headers=CSRF).status_code == 204
    assert client.post("/api/push/subscribe", json=PUSH_SUB, headers=CSRF).status_code == 204  # same phone again
    [row] = admin_db.exec(select(PushSubscription)).all()
    assert row.user_id == user_id

    assert client.post("/api/push/unsubscribe", json={"endpoint": PUSH_SUB["endpoint"]}, headers=CSRF).status_code == 204
    admin_db.expire_all()
    assert admin_db.exec(select(PushSubscription)).all() == []


def test_push_refuses_strangers_and_odd_addresses(client, admin_db, outbox, monkeypatch):
    _vapid_on(monkeypatch)
    assert client.post("/api/push/subscribe", json=PUSH_SUB, headers=CSRF).status_code == 401
    _member(client, admin_db, outbox)
    _login(client)
    assert client.post("/api/push/subscribe", json=PUSH_SUB).status_code == 403  # no CSRF header
    internal = {**PUSH_SUB, "endpoint": "http://redis:6379/"}
    assert client.post("/api/push/subscribe", json=internal, headers=CSRF).status_code == 400


def test_push_is_off_without_keys(client, admin_db, outbox):
    assert client.get("/api/push/key").json() == {"public_key": None}
    _member(client, admin_db, outbox)
    _login(client)
    assert client.post("/api/push/subscribe", json=PUSH_SUB, headers=CSRF).status_code == 503


def test_the_sender_address_is_shown_only_when_mail_is_set_up(client, monkeypatch):
    monkeypatch.setattr(settings, "smtp_username", "")
    monkeypatch.setattr(settings, "smtp_app_password", "")
    assert client.get("/api/web/auth/sender").json() == {"email": None}
    monkeypatch.setattr(settings, "smtp_username", "coach.bot@gmail.com")
    monkeypatch.setattr(settings, "smtp_app_password", "x" * 16)
    monkeypatch.setattr(settings, "smtp_from_email", "")
    assert client.get("/api/web/auth/sender").json() == {"email": "coach.bot@gmail.com"}


def test_mail_carries_a_sender_name(monkeypatch):
    from app.core import email
    monkeypatch.setattr(settings, "smtp_username", "coach.bot@gmail.com")
    monkeypatch.setattr(settings, "smtp_app_password", "x" * 16)
    monkeypatch.setattr(settings, "smtp_from_email", "")
    with patch("smtplib.SMTP") as smtp:
        email.send_email("dana@example.com", "s", "b")
    sent = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
    assert sent["From"] == "Garmin Assistant <coach.bot@gmail.com>"


# --- the coach chat ---------------------------------------------------------------

def _chat_jobs(outbox):
    """The chat jobs queued for the worker (the routers share one Celery app, so one capture)."""
    return [c for c in outbox.call_args_list if c.args[0].startswith("app.tasks.web_")]


def test_the_chat_reads_as_web_rw(client, admin_db, outbox):
    from app.models.chat_message import ChatMessage
    from app.models.training_plan import TrainingPlan
    from app.models.workout import StoredWorkout
    from tests.workout_examples import EXAMPLES

    user_id = _member(client, admin_db, outbox)
    admin_db.add(ChatMessage(user_id=user_id, role="user", content="מטלגרם", channel="telegram"))
    admin_db.add(TrainingPlan(user_id=user_id, discipline="running", plan="p", is_active=False))
    admin_db.add(StoredWorkout(user_id=user_id, sport="running", name="ריצה", spec=EXAMPLES["running"]))
    admin_db.commit()
    _login(client)

    history = client.get("/api/chat/history", headers=CSRF)
    assert history.status_code == 200 and history.json()["messages"][0]["content"] == "מטלגרם"
    cards = client.get("/api/chat/cards", headers=CSRF)
    assert cards.status_code == 200 and [c["kind"] for c in cards.json()["cards"]] == ["plan", "workout"]


def test_a_question_is_queued_and_only_its_sender_can_read_the_answer(client, admin_db, outbox, monkeypatch):
    _member(client, admin_db, outbox)
    _member(client, admin_db, outbox, email="noa@example.com")
    _login(client)

    sent = client.post("/api/chat/send", json={"text": "מה המצב?"}, headers=CSRF)
    assert sent.status_code == 200
    job = sent.json()["job"]
    [queued] = _chat_jobs(outbox)
    assert queued.args[0] == "app.tasks.web_coach_turn_task"
    assert queued.kwargs["task_id"] == job and queued.kwargs["args"][1] == "מה המצב?"

    with patch("app.routers.chat.AsyncResult") as result:
        result.return_value.successful.return_value = True
        result.return_value.result = {"ok": True, "reply": "הכל טוב"}
        assert client.get(f"/api/chat/job/{job}", headers=CSRF).json() == {
            "state": "done", "result": {"ok": True, "reply": "הכל טוב"}
        }
        client.post("/api/web/auth/logout", headers=CSRF)
        _login(client, email="noa@example.com")
        assert client.get(f"/api/chat/job/{job}", headers=CSRF).status_code == 404


def test_the_chat_refuses_strangers_and_floods(client, admin_db, outbox, monkeypatch):
    assert client.post("/api/chat/send", json={"text": "היי"}, headers=CSRF).status_code == 401
    _member(client, admin_db, outbox)
    _login(client)
    assert client.post("/api/chat/send", json={"text": "היי"}).status_code == 403  # no CSRF header
    assert client.post("/api/chat/send", json={"text": "x" * 2001}, headers=CSRF).status_code == 422
    assert client.post("/api/chat/card", json={"action": "delete_everything"}, headers=CSRF).status_code == 422
    codes = [client.post("/api/chat/send", json={"text": "היי"}, headers=CSRF).status_code for _ in range(7)]
    assert codes == [200] * 6 + [429]


# --- connecting Garmin -----------------------------------------------------------

@pytest.fixture
def handoff_keys(monkeypatch):
    from app.core import sealed

    private, public = sealed.generate_keypair()
    monkeypatch.setattr(settings, "garmin_handoff_public_key", public)
    return private


def _connect(client, password="garmin-pass", **extra):
    body = {"email": "Runner@Example.com", "password": password, **extra}
    return client.post("/api/garmin/connect", json=body, headers=CSRF)


def test_connecting_garmin_hands_a_sealed_token_to_the_worker(client, admin_db, outbox, handoff_keys):
    from app.core import sealed
    from app.models.garmin_handoff import GarminTokenHandoff

    user_id = _member(client, admin_db, outbox)
    _login(client)
    with patch("app.routers.web_garmin.login_to_garmin", return_value="token-bundle") as login:
        response = _connect(client, summary_hour=20)

    assert response.status_code == 202
    login.assert_called_once_with("runner@example.com", "garmin-pass")
    row = admin_db.exec(select(GarminTokenHandoff)).one()
    assert row.user_id == user_id and row.summary_hour == 20
    assert sealed.open_sealed(handoff_keys, row.sealed_token) == "token-bundle"
    [task] = [c for c in outbox.call_args_list if c.args[0] == "app.tasks.adopt_garmin_handoff_task"]
    assert task.kwargs["args"] == [user_id]
    # The password went to Garmin and nowhere else: not into the queue.
    assert "garmin-pass" not in repr(outbox.call_args_list)


def test_connecting_garmin_reports_wrong_details_and_leaves_nothing(client, admin_db, outbox, handoff_keys):
    from app.core.garmin_client import GarminAuthError
    from app.models.garmin_handoff import GarminTokenHandoff

    _member(client, admin_db, outbox)
    _login(client)
    with patch("app.routers.web_garmin.login_to_garmin", side_effect=GarminAuthError("no")):
        response = _connect(client)
    assert response.status_code == 400 and "שגויים" in response.json()["detail"]
    assert admin_db.exec(select(GarminTokenHandoff)).all() == []


def test_connecting_garmin_is_rate_limited(client, admin_db, outbox, handoff_keys):
    from app.core.garmin_client import GarminAuthError

    _member(client, admin_db, outbox)
    _login(client)
    with patch("app.routers.web_garmin.login_to_garmin", side_effect=GarminAuthError("no")) as login:
        codes = [_connect(client).status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]
    assert login.call_count == 5  # the sixth never reached Garmin


def test_connecting_garmin_backs_off_when_garmin_blocks(client, admin_db, outbox, handoff_keys):
    from app.core.garmin_client import GarminRateLimitError
    from app.services.garmin_throttle import KEY

    _member(client, admin_db, outbox)
    _login(client)
    try:
        with patch("app.routers.web_garmin.login_to_garmin", side_effect=GarminRateLimitError("429")):
            assert _connect(client).status_code == 429
        with patch("app.routers.web_garmin.login_to_garmin") as login:
            assert _connect(client).status_code == 429
        login.assert_not_called()  # no second knock while Garmin is blocking us
    finally:
        _redis().delete(KEY)


def test_connecting_garmin_needs_a_key_and_a_login(client, admin_db, outbox, monkeypatch):
    monkeypatch.setattr(settings, "garmin_handoff_public_key", "")
    assert _connect(client).status_code == 401
    _member(client, admin_db, outbox)
    _login(client)
    with patch("app.routers.web_garmin.login_to_garmin") as login:
        assert _connect(client).status_code == 503
    login.assert_not_called()


# --- the security log ------------------------------------------------------------

def _audit(admin_db):
    from app.models.audit_event import AuditEvent

    admin_db.expire_all()
    return list(admin_db.exec(select(AuditEvent).order_by(AuditEvent.id)))


def test_logins_resets_and_logout_all_are_logged_as_web_rw(client, admin_db, outbox):
    from app.services import audit

    user_id = _member(client, admin_db, outbox)
    assert _login(client, password="wrong password!!").status_code == 401
    assert _login(client).status_code == 200
    assert client.post("/api/web/auth/logout-all", headers=CSRF).status_code == 200
    client.post("/api/web/auth/password/forgot", json={"email": "dana@example.com"}, headers=CSRF)
    token = _token_from(_emails(outbox)[-1][2], "reset")
    assert client.post(
        "/api/web/auth/password/reset", json={"token": token, "password": "a brand new password"}, headers=CSRF
    ).status_code == 200

    events = [(e.event, e.user_id) for e in _audit(admin_db) if e.event != audit.SIGNUP]
    assert events == [
        (audit.LOGIN_FAILED, user_id),
        (audit.LOGIN_OK, user_id),
        (audit.LOGOUT_ALL, user_id),
        (audit.PASSWORD_RESET, user_id),
    ]
    assert all(e.ip for e in _audit(admin_db))


def test_a_failed_login_to_an_unknown_address_stores_no_address(client, admin_db):
    from app.services import audit

    assert _login(client, email="stranger@example.com").status_code == 401
    [event] = _audit(admin_db)
    assert event.event == audit.LOGIN_FAILED and event.user_id is None
    assert "stranger" not in str(event.detail) and "stranger" not in (event.ip or "")


def test_the_website_role_can_write_the_log_but_not_read_or_erase_it(migrated):
    from sqlalchemy.exc import ProgrammingError

    for statement in ("SELECT * FROM audit_event", "DELETE FROM audit_event", "UPDATE audit_event SET ip = NULL"):
        with Session(migrated) as s, pytest.raises(ProgrammingError, match="permission denied"):
            s.exec(text(statement))


def test_reusing_a_refresh_token_is_logged(client, admin_db, outbox):
    from app.services import audit

    user_id = _member(client, admin_db, outbox)
    _login(client)
    stolen = client.cookies.get(REFRESH_COOKIE)
    assert client.post("/api/web/auth/refresh", headers=CSRF).status_code == 200
    client.cookies.clear()  # the thief sends only the old one, not both
    client.cookies.set(REFRESH_COOKIE, stolen, path="/api/web/auth")
    assert client.post("/api/web/auth/refresh", headers=CSRF).status_code == 401
    assert (audit.SESSION_REUSE, user_id) in [(e.event, e.user_id) for e in _audit(admin_db)]
