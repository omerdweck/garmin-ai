# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The same secret used twice at the same moment: real threads, each with its
own connection as web_rw, against a real Postgres. A one-time link has to
work once however the requests interleave.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from sqlalchemy import event
from sqlmodel import Session, create_engine, select

from app.core import security
from app.core.config import settings
from app.db.session import engine, get_session
from app.models.audit_event import AuditEvent
from app.models.user import User
from app.models.web_auth import SIGNUP_PENDING, WebSession, WebSignup, naive_now
from app.services import audit, web_auth
from app.webapp import app
from tests.test_web_auth_api import (  # noqa: F401
    PASSWORD,
    _connect,
    _login,
    _member,
    admin_db,
    client,
    handoff_keys,
    migrated,
    outbox,
)

THREADS = 6


def _together(bind, action, times=THREADS) -> list:
    """`action(session)` in `times` threads that start at the same instant. An exception is a result too."""
    barrier = threading.Barrier(times)

    def run(_):
        with Session(bind) as s:
            barrier.wait()
            try:
                return action(s)
            except Exception as exc:  # noqa: BLE001 - reported by the assertion
                return exc

    with ThreadPoolExecutor(times) as pool:
        return list(pool.map(run, range(times)))


def _user(db, **fields) -> int:
    fields.setdefault("is_active", True)
    user = User(**fields)
    db.add(user)
    db.commit()
    return user.id


def test_a_reset_link_redeemed_together_works_once(migrated, admin_db):
    user_id = _user(admin_db, email="dana@example.com", hashed_password="x")
    token = web_auth.request_reset(admin_db, "dana@example.com")

    results = _together(migrated, lambda s: web_auth.reset_password(s, token, f"password {threading.get_ident()}"))

    assert sorted(results, key=str) == sorted([user_id] + [None] * (THREADS - 1), key=str)


def test_a_verification_link_redeemed_together_works_once(migrated, admin_db):
    token = web_auth.register(admin_db, "new@example.com", PASSWORD, "New").verify_token
    results = _together(migrated, lambda s: web_auth.verify_email(s, token) is not None)
    assert results.count(True) == 1 and results.count(False) == THREADS - 1


def test_a_bot_link_redeemed_together_works_once(migrated, admin_db):
    user_id = _user(admin_db, telegram_chat_id=5, terms_accepted_at=naive_now())
    token = web_auth.issue_link_token(admin_db, user_id)

    def start(s):
        return web_auth.start_link(s, token, f"a{threading.get_ident()}@example.com", PASSWORD, "Dana").status

    assert sorted(_together(migrated, start)) == [web_auth.LINK_BAD_TOKEN] * (THREADS - 1) + [web_auth.LINK_OK]


def test_a_telegram_link_accepted_from_two_chats_joins_one(admin_db):
    user_id = _user(admin_db, email="dana@example.com", hashed_password="x")
    code = web_auth.telegram_link_token(admin_db, user_id)
    results = _together(engine, lambda s: web_auth.accept_web_link(s, code, chat_id=threading.get_ident())[0])
    assert results.count(web_auth.WEB_LINK_OK) == 1 and len(results) == THREADS
    assert not [r for r in results if isinstance(r, Exception)]


def test_the_owners_decision_is_made_once(admin_db):
    signup = WebSignup(
        email="ron@example.com", password_hash="x", display_name="Ron", status=SIGNUP_PENDING, terms_accepted_at=naive_now()
    )
    admin_db.add(signup)
    admin_db.commit()
    signup_id = signup.id
    results = _together(engine, lambda s: web_auth.decide_signup(s, signup_id, approved=True) is not None)
    assert results.count(True) == 1 and results.count(False) == THREADS - 1


def test_a_form_sent_twice_together_is_not_an_error(migrated, admin_db):
    results = _together(migrated, lambda s: web_auth.register(s, "new@example.com", PASSWORD, "New"))
    assert not [r for r in results if isinstance(r, Exception)]
    assert len(admin_db.exec(select(WebSignup)).all()) == 1


def test_a_refresh_token_used_together_is_traded_once_and_noticed(migrated, admin_db):
    """
    Two holders of one token at the same instant are the browser and a thief.
    If both were answered, one would walk away with a live session and
    nothing would show that the token had been stolen.
    """
    user_id = _user(admin_db, email="dana@example.com", hashed_password="x")
    for _ in range(5):
        web_session, raw = web_auth.start_session(admin_db, user_id, None)
        results = _together(migrated, lambda s: web_auth.refresh(s, raw) is not None)
        assert results.count(True) == 1 and results.count(False) == THREADS - 1
        admin_db.expire_all()
        assert admin_db.get(WebSession, web_session.id).revoked_at is not None
    reuse = admin_db.exec(select(AuditEvent).where(AuditEvent.event == audit.SESSION_REUSE)).all()
    assert len(reuse) == 5


def test_logging_out_with_a_token_just_traded_in_still_ends_the_session(admin_db):
    """One tab refreshed while another pressed "log out" with the cookie it had."""
    user_id = _user(admin_db, email="dana@example.com", hashed_password="x")
    web_session, old = web_auth.start_session(admin_db, user_id, None)
    assert web_auth.refresh(admin_db, old) is not None
    web_auth.end_session(admin_db, old)
    assert not web_auth.session_is_live(admin_db, web_session.id, user_id)


def test_a_reset_and_the_end_of_the_sessions_are_one_step(migrated, admin_db, monkeypatch):
    """Killed between the two, the old password must not be gone while its sessions live on."""
    user_id = _user(admin_db, email="dana@example.com", hashed_password="old")
    web_auth.start_session(admin_db, user_id, None)
    token = web_auth.request_reset(admin_db, "dana@example.com")

    def killed(*_):
        raise RuntimeError("killed")

    monkeypatch.setattr(web_auth, "end_all_sessions", killed)
    with Session(migrated) as s:
        try:
            web_auth.reset_password(s, token, "a brand new password")
        except RuntimeError:
            pass
    admin_db.expire_all()
    assert admin_db.get(User, user_id).hashed_password == "old"


def test_a_slow_garmin_login_holds_no_database_connection(client, migrated, admin_db, outbox, handoff_keys):
    """Garmin can take many seconds to answer; the site's 15 connections must not wait with it."""
    _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    small = create_engine(settings.database_url, pool_size=1, max_overflow=0, pool_timeout=1)

    @event.listens_for(small, "connect")
    def _as_web_rw(dbapi_conn, _record):
        with dbapi_conn.cursor() as cur:
            cur.execute("SET ROLE web_rw")
        dbapi_conn.commit()

    def one_connection():
        with Session(small) as s:
            yield s

    held = []

    def slow_login(*_):
        held.append(small.pool.checkedout())
        return "token-bundle"

    app.dependency_overrides[get_session] = one_connection
    try:
        with patch("app.routers.web_garmin.login_to_garmin", side_effect=slow_login):
            assert _connect(client).status_code == 202
    finally:
        small.dispose()
    assert held == [0]


def test_the_password_in_the_database_after_a_race_is_the_winners(migrated, admin_db):
    user_id = _user(admin_db, email="dana@example.com", hashed_password="x")
    token = web_auth.request_reset(admin_db, "dana@example.com")
    words = iter([f"password number {i}" for i in range(THREADS)])
    lock, winners = threading.Lock(), []

    def reset(s):
        with lock:
            word = next(words)
        if web_auth.reset_password(s, token, word) is not None:
            winners.append(word)

    _together(migrated, reset)
    admin_db.expire_all()
    [winner] = winners
    assert security.verify_password(winner, admin_db.get(User, user_id).hashed_password)
