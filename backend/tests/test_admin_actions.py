# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Stage D: the owner acts from the dashboard - limits, blocking, deletion,
join requests from Telegram and the website - each one in the security log.
"""

from datetime import datetime, timezone

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.audit_event import AuditEvent
from app.models.join_request import STATUS_APPROVED, STATUS_PENDING, JoinRequest
from app.models.usage_event import UsageEvent
from app.models.user import User
from app.models.web_auth import SIGNUP_APPROVED, SIGNUP_PENDING, WebSignup
from app.services import admin_actions, admin_reports, audit
from app.services.sync_lock import _redis
from app.services.usage_limits import MAX_LIMIT_USD
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401


@pytest.fixture(autouse=True)
def clean_redis():
    def wipe():
        for pattern in ("admin-report:*", "ratelimit:*"):
            for key in _redis().scan_iter(pattern):
                _redis().delete(key)

    wipe()
    yield
    wipe()


def _user(db, **fields) -> User:
    user = User(is_active=True, **fields)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _events(db) -> list[tuple]:
    return [(e.event, e.user_id, (e.detail or {}).get("by")) for e in db.exec(select(AuditEvent).order_by(AuditEvent.id))]


def test_limit_block_and_back_to_default_are_logged(admin_db):
    boss = _user(admin_db, is_admin=True)
    dana = _user(admin_db, display_name="דנה")

    admin_actions.set_limit(admin_db, boss.id, dana.id, 0)
    assert admin_db.get(User, dana.id).monthly_cost_limit_usd == 0
    admin_actions.set_limit(admin_db, boss.id, dana.id, None)
    assert admin_db.get(User, dana.id).monthly_cost_limit_usd is None
    assert _events(admin_db) == [(audit.ADMIN_LIMIT, dana.id, boss.id)] * 2

    with pytest.raises(admin_actions.ActionError):
        admin_actions.set_limit(admin_db, boss.id, boss.id, 0)  # never block an admin
    with pytest.raises(admin_actions.ActionError):
        admin_actions.set_limit(admin_db, boss.id, dana.id, MAX_LIMIT_USD + 1)
    with pytest.raises(admin_actions.ActionError):
        admin_actions.set_limit(admin_db, boss.id, 999, 5)


def test_a_personal_limit_shows_on_the_member_page(admin_db):
    boss = _user(admin_db, is_admin=True)
    dana = _user(admin_db, display_name="דנה")
    default = settings.member_monthly_limit_usd
    admin_db.add(UsageEvent(user_id=dana.id, kind="chat", model="m", cost_usd=1.25))
    admin_db.commit()
    admin_actions.set_limit(admin_db, boss.id, dana.id, default + 5)

    page = admin_reports.build(admin_db, f"member-{dana.id}", 7, now=datetime.now(timezone.utc))
    assert (page["user"]["cost_limit"], page["user"]["custom_limit"]) == (default + 5, True)
    assert (page["default_limit"], page["month_cost"], page["user"]["blocked"]) == (default, 1.25, False)


def test_delete_needs_the_name_typed_and_spares_admins(admin_db):
    boss = _user(admin_db, is_admin=True, display_name="אני")
    dana = _user(admin_db, display_name="דנה")

    with pytest.raises(admin_actions.ActionError, match="לא תואם"):
        admin_actions.delete_member(admin_db, boss.id, dana.id, "דנ")
    assert admin_db.get(User, dana.id) is not None
    with pytest.raises(admin_actions.ActionError):
        admin_actions.delete_member(admin_db, boss.id, boss.id, "אני")

    assert admin_actions.delete_member(admin_db, boss.id, dana.id, " דנה ") == "דנה"
    admin_db.expire_all()
    assert admin_db.get(User, dana.id) is None
    # The deletion's own line, then who did it.
    assert _events(admin_db) == [(audit.ACCOUNT_DELETED, None, None), (audit.ADMIN_DELETE, None, boss.id)]


def test_telegram_requests_are_decided_and_the_requester_told(admin_db, monkeypatch):
    from app import tasks

    boss = _user(admin_db, is_admin=True)
    admin_db.add(JoinRequest(telegram_chat_id=777, display_name="רון", status=STATUS_PENDING))
    admin_db.commit()
    told = []
    monkeypatch.setattr(tasks, "send_telegram_message", lambda chat, text, **k: told.append((chat, text)))

    assert tasks.admin_join_decision_task(boss.id, 777, True) == {"ok": True}
    assert admin_db.exec(select(JoinRequest)).one().status == STATUS_APPROVED
    assert told[0][0] == 777 and "אושרה" in told[0][1]
    assert _events(admin_db)[-1][0] == audit.ADMIN_APPROVE

    # Twice: already decided, nobody told again.
    assert tasks.admin_join_decision_task(boss.id, 777, False)["ok"] is False
    assert len(told) == 1


def test_web_signups_are_decided_with_an_email(admin_db, monkeypatch):
    from app import tasks

    boss = _user(admin_db, is_admin=True)
    signup = WebSignup(
        email="ron@example.com", password_hash="x", display_name="רון", status=SIGNUP_PENDING,
        terms_accepted_at=datetime(2026, 12, 1),
    )
    admin_db.add(signup)
    admin_db.commit()
    mailed = []
    monkeypatch.setattr(tasks.send_email_task, "delay", lambda to, subject, body: mailed.append(to))

    assert tasks.admin_signup_decision_task(boss.id, signup.id, True) == {"ok": True}
    admin_db.expire_all()
    stored = admin_db.get(WebSignup, signup.id)
    assert stored.status == SIGNUP_APPROVED and stored.user_id is not None
    assert mailed == ["ron@example.com"]
    assert _events(admin_db)[-1] == (audit.ADMIN_APPROVE, stored.user_id, boss.id)


def test_a_full_house_keeps_the_request_waiting(admin_db, monkeypatch):
    boss = _user(admin_db, is_admin=True)
    monkeypatch.setattr(settings, "max_users", 1)
    admin_db.add(JoinRequest(telegram_chat_id=778, status=STATUS_PENDING))
    admin_db.commit()
    with pytest.raises(admin_actions.ActionError, match="אין מקום"):
        admin_actions.decide_join(admin_db, boss.id, 778, True)
    assert admin_db.exec(select(JoinRequest)).one().status == STATUS_PENDING


def test_new_requests_go_to_the_phone_not_telegram(admin_db, monkeypatch):
    from app import tasks
    from app.services import incidents

    signup = WebSignup(
        email="a@example.com", password_hash="x", display_name="א", status=SIGNUP_PENDING,
        terms_accepted_at=datetime(2026, 12, 1),
    )
    admin_db.add(signup)
    admin_db.commit()
    sent, pushed = [], []
    monkeypatch.setattr(tasks, "send_telegram_message", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(incidents, "push_admins", lambda _s, text, section: pushed.append((text, section)))
    tasks.notify_admin_of_web_signup_task(signup.id)
    assert sent == [] and pushed == [("🌐 בקשת הצטרפות מהאתר: א. ממתינות מהאתר: 1.", "users")]


def test_the_reports_for_requests_the_security_log_and_one_member(admin_db):
    now = datetime.now(timezone.utc)
    boss = _user(admin_db, is_admin=True, display_name="אני")
    dana = _user(admin_db, display_name="דנה", monthly_cost_limit_usd=0)
    admin_db.add(JoinRequest(telegram_chat_id=779, display_name="רון", telegram_username="ron", status=STATUS_PENDING))
    admin_db.commit()
    audit.record(admin_db, audit.LOGIN_OK, user_id=dana.id, ip="1.2.3.4")
    admin_actions.set_limit(admin_db, boss.id, dana.id, 0)

    users = admin_reports.build(admin_db, "users", 30, now=now)
    assert [r["name"] for r in users["requests"]["telegram"]] == ["רון"]
    assert next(u for u in users["users"] if u["id"] == dana.id)["blocked"] is True
    assert admin_reports.build(admin_db, "overview", 30, now=now)["requests"] == 1

    log = admin_reports.build(admin_db, "audit", 30, now=now)
    assert [(e["event"], e["name"], e["by"]) for e in log["events"]] == [
        (audit.ADMIN_LIMIT, "דנה", "אני"), (audit.LOGIN_OK, "דנה", None),
    ]

    page = admin_reports.build(admin_db, f"member-{dana.id}", 7, now=now)
    assert page["found"] and page["user"]["blocked"] and len(page["per_day"]) == 7
    assert [e["event"] for e in page["events"]] == [audit.ADMIN_LIMIT, audit.LOGIN_OK]
    assert admin_reports.build(admin_db, "member-999", 7, now=now) == {"found": False}


def test_action_routes_are_admins_only_and_validated(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    routes = [
        ("/api/admin/users/2/limit", {"usd": 7.5}),
        ("/api/admin/users/2/delete", {"confirm": "דנה"}),
        ("/api/admin/requests/telegram/777", {"approve": True}),
        ("/api/admin/requests/web/3", {"approve": False}),
    ]
    for path, body in routes:
        assert client.post(path, json=body, headers=CSRF).status_code == 403, path
    assert client.get("/api/admin/member/2").status_code == 403

    user = admin_db.get(User, me)
    user.is_admin = True
    admin_db.add(user)
    admin_db.commit()
    assert client.post("/api/admin/users/2/limit", json={"usd": -1}, headers=CSRF).status_code == 422
    # A page left open from when the limit was a number of messages.
    assert client.post("/api/admin/users/2/limit", json={"limit": 60}, headers=CSRF).status_code == 422
    assert client.post("/api/admin/users/2/delete", json={"confirm": ""}, headers=CSRF).status_code == 422
    for path, body in routes:
        assert "job" in client.post(path, json=body, headers=CSRF).json(), path
    assert "job" in client.get("/api/admin/member/2").json()
    started = [c.args[0] for c in outbox.call_args_list if c.args[0].startswith("app.tasks.admin_")]
    assert started == [
        "app.tasks.admin_set_limit_task", "app.tasks.admin_delete_user_task",
        "app.tasks.admin_join_decision_task", "app.tasks.admin_signup_decision_task", "app.tasks.admin_report_task",
    ]
