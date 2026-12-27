# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Stage C: members send feedback from the bot or the website, the owner's
phone hears of it, the owner answers from the dashboard and the answer
reaches the member as plain text.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlmodel import select
from telegram.ext import ApplicationHandlerStop

from app.models.feedback import Feedback
from app.models.notification import Notification
from app.models.user import User
from app.services import admin_reports, feedback
from app.services.sync_lock import _redis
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


def test_submit_cleans_checks_and_limits(admin_db):
    me = _user(admin_db, display_name="דנה")
    item = feedback.submit(admin_db, me.id, "bot", "idea", "  מצב לילה *בבקשה*  ", "bot")
    assert item.text == "מצב לילה *בבקשה*" and item.status == "new"

    with pytest.raises(feedback.FeedbackError):
        feedback.submit(admin_db, me.id, "web", "idea", "   ")
    with pytest.raises(feedback.FeedbackError):
        feedback.submit(admin_db, me.id, "web", "complaint", "x")
    with pytest.raises(feedback.FeedbackError):
        feedback.submit(admin_db, me.id, "web", "bug", "x" * 2001)

    for _ in range(feedback.DAILY_LIMIT - 1):
        feedback.submit(admin_db, me.id, "web", "bug", "עוד")
    with pytest.raises(feedback.FeedbackError, match="עד 5"):
        feedback.submit(admin_db, me.id, "web", "bug", "אחת יותר מדי")
    assert len(admin_db.exec(select(Feedback)).all()) == feedback.DAILY_LIMIT


def test_the_owner_notice_names_the_member_and_cuts_long_text(admin_db):
    me = _user(admin_db, display_name="דנה")
    item = feedback.submit(admin_db, me.id, "web", "bug", "א" * 300)
    text = feedback.notice(admin_db, item)
    assert text.startswith("🐞 באג חדש מדנה:") and text.endswith("…") and len(text) < 160


def test_the_website_route_runs_in_the_worker(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    body = {"category": "idea", "text": "גרף שינה שבועי", "context": "settings"}
    assert client.post("/api/feedback", json=body).status_code == 403  # no same-site header
    assert client.post("/api/feedback", json={**body, "category": "spam"}, headers=CSRF).status_code == 422
    assert client.post("/api/feedback", json={**body, "context": "<b>"}, headers=CSRF).status_code == 422
    assert "job" in client.post("/api/feedback", json=body, headers=CSRF).json()
    [args] = [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == "app.tasks.submit_feedback_task"]
    assert args == [me, "idea", "גרף שינה שבועי", "settings"]


def test_the_task_stores_it_and_tells_the_owner(admin_db, monkeypatch):
    from app import tasks

    me = _user(admin_db, display_name="דנה")
    told = []
    monkeypatch.setattr(tasks.admin_notice_task, "delay", lambda *a: told.append(a))
    admin_reports.keep("feedback", 30, {"items": []})

    assert tasks.submit_feedback_task(me.id, "idea", "גרף שינה", "settings") == {"ok": True}
    assert told == [("💡 רעיון חדש מדנה: גרף שינה", "feedback")]
    assert admin_reports.cached("feedback", 30) is None
    assert tasks.submit_feedback_task(me.id, "idea", "  ") == {"ok": False, "message": "כתוב כמה מילים לפני השליחה."}


def test_the_reply_reaches_the_member_as_plain_text(admin_db, monkeypatch):
    from app import tasks

    boss = _user(admin_db, is_admin=True)
    me = _user(admin_db, display_name="דנה", telegram_chat_id=555)
    item = feedback.submit(admin_db, me.id, "bot", "bug", "הגרף *נשבר*")
    sent = []
    monkeypatch.setattr("app.services.delivery.send_telegram_message", lambda *a, **k: sent.append((a, k)))
    monkeypatch.setattr("app.services.push.send_to_user", lambda *a, **k: 0)

    assert tasks.feedback_reply_task(boss.id, item.id, "תוקן_בגרסה הבאה") == {"ok": True}
    [(args, kwargs)] = sent
    assert args[0] == 555 and kwargs["markdown"] is False
    assert "«הגרף *נשבר*»" in args[1] and args[1].endswith("תוקן_בגרסה הבאה")

    admin_db.expire_all()
    stored = admin_db.get(Feedback, item.id)
    assert stored.status == "done" and stored.admin_reply == "תוקן_בגרסה הבאה"
    [note] = admin_db.exec(select(Notification)).all()
    assert note.user_id == me.id and note.kind == "feedback"

    assert tasks.feedback_reply_task(boss.id, 999, "x")["ok"] is False


def test_status_changes_and_the_inbox_report(admin_db):
    from datetime import datetime, timezone

    from app import tasks

    me = _user(admin_db, display_name="דנה")
    boss = _user(admin_db, is_admin=True)
    first = feedback.submit(admin_db, me.id, "bot", "bug", "אחד")
    feedback.submit(admin_db, me.id, "web", "idea", "שתיים", "coach")
    assert tasks.feedback_status_task(boss.id, first.id, "read") == {"ok": True}

    report = admin_reports.build(admin_db, "feedback", 30, now=datetime.now(timezone.utc))
    assert report["counts"] == {"new": 1, "read": 1, "done": 0}
    assert {i["name"] for i in report["items"]} == {"דנה"}
    overview = admin_reports.build(admin_db, "overview", 30, now=datetime.now(timezone.utc))
    assert overview["feedback"] == {"new": 1}


def test_feedback_routes_are_admins_only(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    assert client.post("/api/admin/feedback/1/reply", json={"text": "x"}, headers=CSRF).status_code == 403
    user = admin_db.get(User, me)
    user.is_admin = True
    admin_db.add(user)
    admin_db.commit()
    assert client.post("/api/admin/feedback/1/status", json={"status": "gone"}, headers=CSRF).status_code == 422
    assert "job" in client.post("/api/admin/feedback/1/reply", json={"text": "תודה"}, headers=CSRF).json()
    assert "job" in client.post("/api/admin/feedback/1/status", json={"status": "done"}, headers=CSRF).json()


# --- the bot -----------------------------------------------------------------------------

def _update(text=None, data=None, chat_id=555):
    message = SimpleNamespace(text=text, reply_text=AsyncMock())
    query = SimpleNamespace(data=data, answer=AsyncMock(), edit_message_text=AsyncMock()) if data else None
    chat = SimpleNamespace(id=chat_id, send_message=AsyncMock())
    return SimpleNamespace(message=message, callback_query=query, effective_chat=chat)


def test_the_bot_flow_takes_the_text_away_from_the_coach(admin_db, monkeypatch):
    from app import tasks
    from app.bot import feedback as bot_feedback

    me = _user(admin_db, display_name="דנה", telegram_chat_id=555)
    told = []
    monkeypatch.setattr(tasks.admin_notice_task, "delay", lambda *a: told.append(a))
    context = SimpleNamespace(user_data={})

    # Nothing waiting: the text passes on to the forms and the coach.
    asyncio.run(bot_feedback.on_feedback_text(_update(text="כמה צעדים?"), context))

    asyncio.run(bot_feedback.on_feedback_action(_update(data="feedback:cat:idea"), context))
    assert context.user_data[bot_feedback.FEEDBACK_KEY] == {"category": "idea"}

    update = _update(text="תוסיפו מצב לילה")
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(bot_feedback.on_feedback_text(update, context))
    assert bot_feedback.FEEDBACK_KEY not in context.user_data
    update.message.reply_text.assert_awaited_once()
    [row] = admin_db.exec(select(Feedback)).all()
    assert (row.user_id, row.channel, row.category, row.text) == (me.id, "bot", "idea", "תוסיפו מצב לילה")
    assert told and told[0][1] == "feedback"


def test_a_menu_button_ends_the_wait(admin_db):
    from app.bot import feedback as bot_feedback
    from app.bot.common import BTN_SYNC

    _user(admin_db, telegram_chat_id=555)
    context = SimpleNamespace(user_data={bot_feedback.FEEDBACK_KEY: {"category": "bug"}})
    asyncio.run(bot_feedback.on_feedback_text(_update(text=BTN_SYNC), context))  # no stop: the button works
    assert context.user_data == {}
    assert admin_db.exec(select(Feedback)).all() == []


def test_the_settings_menu_offers_feedback():
    from app.bot.common import _settings_keyboard

    datas = [b.callback_data for row in _settings_keyboard().inline_keyboard for b in row]
    assert "feedback:start" in datas


def test_the_website_role_cannot_touch_feedback(migrated):
    """The website hands feedback to the worker; its own database role never sees anyone's."""
    from sqlalchemy import text
    from sqlalchemy.exc import ProgrammingError
    from sqlmodel import Session

    for statement in ("SELECT * FROM feedback", "INSERT INTO feedback (user_id) VALUES (1)", "DELETE FROM feedback"):
        with Session(migrated) as s, pytest.raises(ProgrammingError, match="permission denied"):
            s.exec(text(statement))
