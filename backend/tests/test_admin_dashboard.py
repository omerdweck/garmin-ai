# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The owner's dashboard, stage A: who may see it, the activity counters, and
the reports the worker builds.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlmodel import select

from app.core.config import settings
from app.db.session import engine
from app.models.activity_hour import ActivityHour
from app.models.chat_message import ChatMessage
from app.models.garmin_account import GarminAccount
from app.models.usage_event import UsageEvent
from app.models.user import User
from app.services import activity, admin_reports
from app.services.sync_lock import _redis
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401

# 12:00 in Israel on a Tuesday, in winter (UTC+2).
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clean_redis():
    def wipe():
        for pattern in ("activity:*", "activity-names", "admin-report:*", "ratelimit:admin-report:*"):
            for key in _redis().scan_iter(pattern):
                _redis().delete(key)

    wipe()
    yield
    wipe()


def _jobs(outbox, task):
    return [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == task]


def _user(db, **fields) -> User:
    user = User(is_active=True, **fields)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _naive(stamp: datetime) -> datetime:
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


# --- who may see it --------------------------------------------------------------

def test_a_member_who_is_not_admin_is_refused(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    assert client.get("/api/web/me").json()["is_admin"] is False
    assert client.get("/api/admin/report?section=overview").status_code == 403
    assert _jobs(outbox, "app.tasks.admin_report_task") == []


def test_no_login_is_401(client):
    assert client.get("/api/admin/report?section=overview").status_code == 401


def test_the_admin_flag_is_read_from_the_database_each_time(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    user = admin_db.get(User, me)
    user.is_admin = True
    admin_db.add(user)
    admin_db.commit()

    assert client.get("/api/web/me").json()["is_admin"] is True
    answer = client.get("/api/admin/report?section=ai&days=7").json()
    assert "job" in answer
    assert _jobs(outbox, "app.tasks.admin_report_task") == [[me, "ai", 7]]

    # Taken away: the same logged-in session stops at once.
    user.is_admin = False
    admin_db.add(user)
    admin_db.commit()
    assert client.get("/api/admin/report?section=ai&days=7").status_code == 403


def test_a_cached_report_is_answered_at_once(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    admin_db.exec(text('UPDATE "user" SET is_admin = true WHERE id = :id').bindparams(id=me))
    admin_db.commit()

    admin_reports.keep("users", 30, {"users": [], "days": 30})
    assert client.get("/api/admin/report?section=users&days=30").json() == {"report": {"users": [], "days": 30}}
    assert _jobs(outbox, "app.tasks.admin_report_task") == []


def test_unknown_sections_and_ranges_are_refused(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    admin_db.exec(text('UPDATE "user" SET is_admin = true WHERE id = :id').bindparams(id=me))
    admin_db.commit()
    assert client.get("/api/admin/report?section=secrets").status_code == 422
    assert client.get("/api/admin/report?section=users&days=8").status_code == 422


def test_the_web_roles_read_the_flag_but_not_the_activity(migrated, admin_db):
    """The web processes may see is_admin, and nothing of activity_hour."""
    for role in ("web_rw", "miniapp_ro"):
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                conn.execute(text(f"SET LOCAL ROLE {role}"))
                conn.execute(text('SELECT id, is_admin FROM "user"'))
            finally:
                trans.rollback()
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                conn.execute(text(f"SET LOCAL ROLE {role}"))
                with pytest.raises(ProgrammingError):
                    conn.execute(text("SELECT * FROM activity_hour"))
            finally:
                trans.rollback()
        for table in ("incident", "server_sample"):
            with engine.connect() as conn:
                trans = conn.begin()
                try:
                    conn.execute(text(f"SET LOCAL ROLE {role}"))
                    with pytest.raises(ProgrammingError):
                        conn.execute(text(f"SELECT * FROM {table}"))
                finally:
                    trans.rollback()


# --- activity counters -------------------------------------------------------------

def test_activity_is_counted_and_copied_once(admin_db):
    member = _user(admin_db, telegram_chat_id=555)
    web = _user(admin_db, email="w@example.com")
    hour = NOW.replace(minute=0)

    for _ in range(3):
        activity.record_chat(555, now=NOW)
    activity.record_chat(999, now=NOW)  # nobody we know
    activity.record_user(web.id, "web", now=NOW)
    activity.record_user(web.id, "miniapp", now=NOW + timedelta(hours=1))
    activity.record_user(web.id, "fax", now=NOW)  # not a channel

    assert activity.flush(admin_db) == 3
    # Twice in a row, and again after a late request: overwritten, never added.
    assert activity.flush(admin_db) == 3
    activity.record_chat(555, now=NOW)
    activity.flush(admin_db)

    rows = {(r.user_id, r.hour, r.channel): r.requests for r in admin_db.exec(select(ActivityHour)).all()}
    assert rows == {
        (member.id, _naive(hour), "bot"): 4,
        (web.id, _naive(hour), "web"): 1,
        (web.id, _naive(hour + timedelta(hours=1)), "miniapp"): 1,
    }


def test_page_requests_are_counted_per_channel(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    client.get("/api/web/me")
    activity.flush(admin_db)
    rows = admin_db.exec(select(ActivityHour).where(ActivityHour.user_id == me)).all()
    assert [r.channel for r in rows] == ["web"] and rows[0].requests >= 1


# --- the reports ---------------------------------------------------------------------

@pytest.fixture
def world(admin_db):
    """Two members with a little history around NOW."""
    a = _user(admin_db, telegram_chat_id=1, created_at=_naive(NOW - timedelta(days=40)))
    b = _user(admin_db, email="b@example.com", created_at=_naive(NOW - timedelta(days=2)))
    admin_db.add(GarminAccount(user_id=a.id, encrypted_token="x", last_sync_at=_naive(NOW - timedelta(hours=2))))
    admin_db.add(GarminAccount(user_id=b.id, encrypted_token="x", last_sync_at=None, last_sync_error="login expired\ntrace"))
    for uid, hours_ago, channel, n in [
        (a.id, 1, "bot", 5),  # today, 11:00 Israel
        (a.id, 26, "bot", 2),  # yesterday
        (b.id, 3, "web", 7),  # today, 09:00 Israel
        (b.id, 24 * 8, "miniapp", 1),  # last week
    ]:
        hour = _naive(NOW - timedelta(hours=hours_ago))
        admin_db.add(ActivityHour(user_id=uid, hour=hour, channel=channel, requests=n))
    for uid, hours_ago, kind, tokens, cost in [
        (a.id, 1, "chat", 1000, 0.01),
        (a.id, 1, "chat", 500, 0.005),
        (a.id, 30, "daily_summary", 2000, 0.02),
        (b.id, 2, "chat", 300, 0.003),
    ]:
        admin_db.add(
            UsageEvent(
                user_id=uid, created_at=_naive(NOW - timedelta(hours=hours_ago)), kind=kind, model="claude-test",
                input_tokens=tokens // 2, output_tokens=tokens // 4, cache_read_tokens=tokens // 4, cost_usd=cost,
            )
        )
    admin_db.add(ChatMessage(user_id=a.id, role="user", content="hi", created_at=_naive(NOW - timedelta(hours=1))))
    admin_db.add(ChatMessage(user_id=a.id, role="assistant", content="hello", created_at=_naive(NOW - timedelta(hours=1))))
    admin_db.add(ChatMessage(user_id=b.id, role="user", content="old", created_at=_naive(NOW - timedelta(days=3))))
    admin_db.commit()
    return a, b


def test_overview(admin_db, world):
    report = admin_reports.build(admin_db, "overview", 30, now=NOW)
    assert report["users"] == {"total": 2, "new_7d": 1, "telegram": 1, "web": 1, "garmin": 2}
    assert report["active"] == {"today": 2, "d7": 2, "d30": 2}
    assert report["messages_today"] == 1
    assert report["tokens"] == {"today": 1800, "month": 3800}
    assert report["cost"]["today"] == pytest.approx(0.018) and report["cost"]["month"] == pytest.approx(0.038)
    assert report["cost"]["budget"] == settings.ai_monthly_budget_usd
    assert len(report["days"]) == 14 and report["days"][-1]["date"] == "2026-12-15"
    assert report["days"][-1]["active"] == 2 and report["days"][-2]["active"] == 1
    assert [u["id"] for u in report["newest"]] == [world[1].id, world[0].id]


def test_users(admin_db, world):
    a, b = world
    rows = {u["id"]: u for u in admin_reports.build(admin_db, "users", 7, now=NOW)["users"]}
    assert rows[a.id]["requests"] == 7 and rows[a.id]["messages"] == 1
    assert rows[a.id]["tokens"] == 3500 and rows[a.id]["calls"] == 3
    assert rows[a.id]["garmin"]["linked"] is True
    # Last week's mini-app visit is outside the 7 days, but still "last active".
    assert rows[b.id]["requests"] == 7 and rows[b.id]["channels_used"] == ["web"]
    assert rows[b.id]["garmin"]["error"] == "login expired"
    assert rows[a.id]["daily_limit"] == settings.daily_message_limit


def test_ai(admin_db, world):
    report = admin_reports.build(admin_db, "ai", 7, now=NOW)
    assert report["kinds"] == ["chat", "daily_summary"]
    assert report["daily"][-1]["tokens"] == {"chat": 1800}
    assert report["daily"][-2]["tokens"] == {"daily_summary": 2000}
    assert report["totals"]["calls"] == 4 and report["totals"]["users"] == 2
    # 950 cache reads of (1900 input + 950 cache) prompt tokens.
    assert report["totals"]["cache_hit"] == pytest.approx(0.333, abs=0.001)
    assert report["by_model"][0]["model"] == "claude-test"
    assert report["top_users"][0]["id"] == world[0].id
    assert report["month"]["days"][-1]["cost"] == pytest.approx(0.038)


def test_activity(admin_db, world):
    report = admin_reports.build(admin_db, "activity", 7, now=NOW, redis=_redis())
    # Tuesday (dow 2): 11:00 and 09:00 Israel time.
    heat = {(d, h): n for d, h, n in report["heatmap"]}
    assert heat[(2, 11)] == 5 and heat[(2, 9)] == 7
    today = report["daily"][-1]
    assert today["dau"] == 2 and today["bot"] == 5 and today["web"] == 7
    assert report["daily"][-2]["dau"] == 1
    assert today["wau"] == 2
    assert report["garmin"] == {"linked": 2, "stale": 1, "errors": 1, "throttled": report["garmin"]["throttled"]}
    assert set(report["queues"]) >= {"celery"}


def test_the_worker_task_builds_and_keeps_the_report(admin_db, world, monkeypatch):
    from app import tasks

    boss = _user(admin_db, is_admin=True)
    result = tasks.admin_report_task(boss.id, "overview", 30)
    assert result["ok"] is True and result["report"]["users"]["total"] == 3
    assert admin_reports.cached("overview", 30)["users"]["total"] == 3


# --- names -----------------------------------------------------------------------------

def test_telegram_names_are_kept_and_the_website_name_wins(admin_db):
    bot_only = _user(admin_db, telegram_chat_id=777)
    both = _user(admin_db, telegram_chat_id=778, email="both@example.com", display_name="דנה מהאתר")

    activity.record_chat(777, now=NOW, name="Yoav Levi", username="yoavl")
    activity.record_chat(778, now=NOW, name="Dana T", username="danat")
    activity.flush(admin_db)

    admin_db.refresh(bot_only)
    admin_db.refresh(both)
    assert (bot_only.display_name, bot_only.telegram_username) == ("Yoav Levi", "yoavl")
    assert (both.display_name, both.telegram_username) == ("דנה מהאתר", "danat")
    assert _redis().hlen(activity.NAMES_KEY) == 0

    # A name changed in Telegram follows.
    activity.record_chat(777, now=NOW, name="Yoav L", username="yoavl")
    activity.flush(admin_db)
    admin_db.refresh(bot_only)
    assert bot_only.display_name == "Yoav L"


def test_every_member_has_a_name_in_the_reports(admin_db):
    named = _user(admin_db, display_name="מיכל")
    handle = _user(admin_db, telegram_chat_id=5, telegram_username="ron")
    mail = _user(admin_db, email="shira.k@example.com")
    bare = _user(admin_db, telegram_chat_id=6)
    rows = {u["id"]: u["name"] for u in admin_reports.build(admin_db, "users", 7, now=NOW)["users"]}
    assert rows[named.id] == "מיכל"
    assert rows[handle.id] == "@ron"
    assert rows[mail.id] == "shira.k"
    assert rows[bare.id] == f"משתמש {bare.id}"
