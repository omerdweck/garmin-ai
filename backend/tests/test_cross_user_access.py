# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Member A tries everything on what belongs to member B, by its id: through
the API as web_rw, and in the worker tasks behind it, which run with full
rights and so have only their own checks. Nothing of B's may be shown,
changed or deleted.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import select

from app import tasks
from app.core import clock
from app.core.config import settings
from app.core.security import create_web_token
from app.db.session import engine
from app.models.activity import Activity
from app.models.athlete_profile import CoachNote
from app.models.calorie_entry import CalorieEntry
from app.models.chat_message import ChatMessage
from app.models.goal_race import GoalRace
from app.models.notification import Notification
from app.models.passkey import Passkey
from app.models.push_subscription import PushSubscription
from app.models.training_plan import TrainingPlan
from app.models.user import User
from app.models.web_auth import AuthToken
from app.models.widget_key import WidgetKey
from app.models.workout import StoredWorkout
from app.routers.chat import _job_key
from app.services import web_auth, widget
from app.services.account_lifecycle import _user_owned_tables
from app.services.sync_lock import _redis
from app.webapp import app
from tests.test_web_auth_api import (  # noqa: F401
    ACCESS_COOKIE,
    CSRF,
    PUSH_SUB,
    REFRESH_COOKIE,
    _vapid_on,
    admin_db,
    client,
    migrated,
    outbox,
)
from tests.workout_examples import EXAMPLES

SECRET = "belongs-to-b"
JOB = "11111111-1111-4111-8111-111111111111"


def _everything_of(user_id: int) -> dict:
    """Every row of every table that carries this user's id, and the user itself."""
    with engine.connect() as conn:
        rows = {
            t.name: conn.execute(t.select().where(t.c.user_id == user_id).order_by(*t.primary_key.columns)).mappings().all()
            for t in _user_owned_tables()
        }
        rows["user"] = conn.execute(text('SELECT * FROM "user" WHERE id = :id'), {"id": user_id}).mappings().all()
    return {name: [dict(r) for r in found] for name, found in rows.items()}


@pytest.fixture
def b(admin_db):
    """Member B, with one of everything. Returns the ids."""
    db = admin_db
    today = clock.today()
    a_user = User(telegram_chat_id=1, email="a@example.com", is_active=True, daily_calorie_target=2000)
    b_user = User(telegram_chat_id=2, email="b@example.com", is_active=True, daily_calorie_target=2000)
    db.add(a_user)
    db.commit()
    db.add(b_user)
    db.commit()
    uid = b_user.id
    rows = {
        "activity": Activity(
            user_id=uid, garmin_activity_id=9, activity_name=SECRET, activity_type="running",
            start_time=clock.now_utc(), duration_seconds=60,
        ),
        "manual": Activity(
            user_id=uid, source="manual", activity_name=SECRET, activity_type="running",
            start_time=clock.now_utc(), duration_seconds=60,
        ),
        "draft": StoredWorkout(user_id=uid, sport="running", name=SECRET, spec=EXAMPLES["running"]),
        "planned": StoredWorkout(
            user_id=uid, sport="running", name=SECRET, spec=EXAMPLES["running"], status="planned", scheduled_for=today
        ),
        "sent": StoredWorkout(
            user_id=uid, sport="running", name=SECRET, spec=EXAMPLES["running"], status="sent", scheduled_for=today,
            garmin_workout_id=5, garmin_schedule_id=6,
        ),
        "week": StoredWorkout(
            user_id=uid, sport="running", name=SECRET, spec=EXAMPLES["running"], proposal_id="week-of-b",
            scheduled_for=today + timedelta(days=1),
        ),
        "plan": TrainingPlan(user_id=uid, discipline="running", plan=SECRET, is_active=False),
        "entry": CalorieEntry(user_id=uid, entry_date=today, calories=4321),
        "note": CoachNote(user_id=uid, text=SECRET),
        "notification": Notification(user_id=uid, kind="reminder", text=SECRET, source_key="k"),
        "message": ChatMessage(user_id=uid, role="user", content=SECRET, channel="web"),
        "passkey": Passkey(user_id=uid, credential_id=b"b", public_key=b"k", name=SECRET),
        "push": PushSubscription(user_id=uid, endpoint=PUSH_SUB["endpoint"], p256dh="k" * 80, auth="a" * 22),
        "race": GoalRace(user_id=uid, name=SECRET, race_date=today + timedelta(days=30), distance_m=10_000),
    }
    for row in rows.values():
        db.add(row)
    db.commit()
    ids = {name: row.id for name, row in rows.items()}
    widget.create_key(db, uid)
    return {**ids, "me": a_user.id, "user": uid}


@pytest.fixture
def a(client, admin_db, b, monkeypatch):
    """Member A's browser."""
    _vapid_on(monkeypatch)
    web_session, _ = web_auth.start_session(admin_db, b["me"], None)
    c = TestClient(app, headers=CSRF)
    c.cookies.set(ACCESS_COOKIE, create_web_token(b["me"], web_session.id), path="/api")
    return c


def test_reading_by_id(a, b):
    before = _everything_of(b["user"])
    _redis().set(_job_key(JOB), b["user"], ex=60)
    try:
        for path in (
            f"/api/activities/{b['activity']}", f"/api/activities/{b['manual']}",
            f"/api/workouts/{b['draft']}", f"/api/workouts/{b['planned']}", f"/api/workouts/{b['sent']}",
            f"/api/chat/job/{JOB}",
        ):
            answer = a.get(path)
            assert answer.status_code == 404 and SECRET not in answer.text, path
    finally:
        _redis().delete(_job_key(JOB))
    assert _everything_of(b["user"]) == before


def test_the_lists_hold_only_ones_own(a, b):
    month = clock.today().strftime("%Y-%m")
    for path in (
        "/api/me", "/api/web/me", "/api/today", "/api/goals", "/api/records", "/api/calendar", "/api/workouts", "/api/load",
        "/api/health-metrics", "/api/muscles", "/api/activities", f"/api/activities?before={b['activity']}",
        f"/api/activities/month?month={month}", "/api/notifications", f"/api/notifications?before={b['notification'] + 1}",
        "/api/chat/history", f"/api/chat/history?before={b['message'] + 1}", "/api/chat/history?after=0", "/api/chat/cards",
        "/api/schedule", "/api/calories", "/api/manual", "/api/settings", "/api/settings/profile", "/api/avatar",
        "/api/web/auth/passkeys", "/api/widget/key", "/api/notifications/unread", "/api/sync-status",
    ):
        answer = a.get(path)
        assert answer.status_code == 200, (path, answer.text)
        assert SECRET not in answer.text and "4321" not in answer.text and "b@example.com" not in answer.text, path
    assert a.get("/api/web/auth/passkeys").json() == {"passkeys": []}
    assert a.get("/api/widget/key").json()["active"] is False
    assert a.get("/api/notifications/unread").json() == {"unread": 0}


def test_changing_by_id(a, b):
    before = _everything_of(b["user"])
    assert a.post(f"/api/web/auth/passkeys/{b['passkey']}/delete").status_code == 404
    assert a.post("/api/notifications/read", json={"ids": [b["notification"]]}).json() == {"unread": 0}
    assert a.post("/api/notifications/read", json={"all": True}).status_code == 200
    assert a.post("/api/push/unsubscribe", json={"endpoint": PUSH_SUB["endpoint"]}).status_code == 204
    assert a.post("/api/widget/key/revoke", json={}).status_code == 200
    assert a.post("/api/widget/key", json={}).status_code == 200
    assert a.post("/api/web/auth/logout-all", json={}).status_code == 200
    assert _everything_of(b["user"]) == before


def test_the_worker_checks_the_owner_too(admin_db, b, monkeypatch):
    """As if A's request had carried B's ids: the task gets A's user id and B's things."""
    monkeypatch.setattr(settings, "workout_upload_sports", "running")
    me, today = b["me"], clock.today().isoformat()
    before = _everything_of(b["user"])
    results = []
    with (
        patch("app.tasks.send_telegram_message"),
        patch("app.tasks.send_telegram_document") as document,
        patch("app.services.workouts.open_garmin") as garmin,
        patch("app.services.garmin_session.open_garmin", garmin),
    ):
        for row in ("draft", "planned", "sent", "week"):
            for action in ("workout_save", "workout_send", "workout_discard"):
                results.append(tasks.web_card_action_task(me, action, b[row], today, None))
            for action in ("workout_move", "workout_send", "workout_edit", "workout_delete"):
                params = {"workout_id": b[row], "date": today, "spec": EXAMPLES["running"]}
                results.append(tasks.web_planner_task(me, action, params))
            for fmt in ("fit", "zwo", "erg", "mrc"):
                results.append(tasks.web_planner_task(me, "workout_file", {"workout_id": b[row], "format": fmt}))
            tasks.send_workout_task(me, b[row], today)
            tasks.workout_fit_task(me, b[row])
            tasks.remove_workout_task(me, b[row])
            tasks.remove_workout_task(me, b[row], tell=False)
        for action in ("week_all", "week_keep", "week_drop"):
            results.append(tasks.web_card_action_task(me, action, None, None, "week-of-b"))
        for action in ("plan_approve", "plan_discard"):
            results.append(tasks.web_card_action_task(me, action, None, None, None))
        results.append(tasks.web_planner_task(me, "cal_delete", {"entry_id": b["entry"]}))
        for row in ("activity", "manual"):
            results.append(tasks.web_planner_task(me, "manual_delete", {"activity_id": b[row]}))
        results.append(tasks.web_planner_task(me, "race_delete", {}))
        results.append(tasks.web_account_task(me, "delete_note", b["note"]))
        garmin.assert_not_called()
        document.assert_not_called()
    assert [r for r in results if r["ok"]] == []
    assert SECRET not in repr(results)

    # These have something of A's own to do, and must stop there.
    assert tasks.web_account_task(me, "clear_notes")["ok"] is True
    with patch("app.core.telegram_client.send_telegram_message"):
        assert tasks.web_account_task(me, "pause_garmin")["ok"] is True
        assert tasks.web_account_task(me, "delete_account")["ok"] is True
    assert _everything_of(b["user"]) == before
    admin_db.expire_all()
    assert admin_db.get(User, me) is None


def test_fields_nobody_asked_for_change_nothing(a, b, admin_db, outbox):
    """is_admin, is_active and user_id in a body are not settings, whoever sends them."""
    extra = {
        "is_admin": True, "is_active": False, "user_id": b["user"], "id": b["user"], "monthly_cost_limit_usd": 100,
        "email": "evil@example.com", "hashed_password": "x", "telegram_chat_id": 5, "admin_id": b["user"],
    }
    theirs, mine = _everything_of(b["user"]), _everything_of(b["me"])["user"]
    outbox.reset_mock()
    # The background tasks here only read; what is queued is checked below.
    assert a.put("/api/settings", json=extra).status_code == 200
    assert a.put("/api/avatar", json=extra).status_code == 200
    assert a.post("/api/notifications/read", json={**extra, "all": True}).status_code == 200
    assert a.post("/api/push/subscribe", json={**PUSH_SUB, "endpoint": PUSH_SUB["endpoint"] + "2", **extra}).status_code == 204
    assert a.post("/api/chat/send", json={"text": "היי", **extra}).status_code == 200
    assert a.post("/api/feedback", json={"category": "bug", "text": "x", **extra}).status_code == 200
    assert a.post("/api/settings/action", json={"action": "clear_notes", **extra}).status_code == 200
    assert a.post("/api/planner/action", json={"action": "race_delete", **extra}).status_code == 200
    assert a.post("/api/chat/card", json={"action": "plan_discard", **extra}).status_code == 200

    assert _everything_of(b["user"]) == theirs
    assert _everything_of(b["me"])["user"] == mine
    queued = [c.kwargs["args"] for c in outbox.call_args_list if "task_id" in c.kwargs]
    assert len(queued) == 5
    assert all(args[0] == b["me"] for args in queued)
    assert "is_admin" not in repr(queued) and "evil@" not in repr(queued)


def test_signing_up_cannot_ask_for_more(client, admin_db):
    body = {
        "email": "new@example.com", "password": "correct horse battery", "display_name": "New", "accept_terms": True,
        "status": "approved", "user_id": 1, "is_admin": True,
    }
    assert client.post("/api/web/auth/register", json=body, headers=CSRF).status_code == 202
    from app.models.web_auth import WebSignup

    row = admin_db.exec(select(WebSignup)).one()
    assert (row.status, row.user_id) == ("unverified", None)
    assert admin_db.exec(select(User)).all() == []


def test_one_members_key_code_and_session_are_not_anothers(a, b, admin_db):
    """What names its own owner: the widget key, the Telegram code, and a session id inside a token."""
    keys = admin_db.exec(select(WidgetKey)).all()
    assert [k.user_id for k in keys] == [b["user"]]
    assert a.post("/api/web/auth/telegram-link", json={}).status_code == 503  # no bot in the tests
    assert admin_db.exec(select(AuthToken).where(AuthToken.user_id == b["user"])).all() == []

    theirs, raw = web_auth.start_session(admin_db, b["user"], None)
    forged = TestClient(app, headers=CSRF)
    forged.cookies.set(ACCESS_COOKIE, create_web_token(b["me"], theirs.id), path="/api")
    assert forged.get("/api/me").status_code == 401
    forged.cookies.set(REFRESH_COOKIE, raw, path="/api/web/auth")
    assert forged.post("/api/web/auth/refresh").status_code == 200
    assert forged.get("/api/me").json()["user_id"] == b["user"]  # the refresh token alone says whose it is
