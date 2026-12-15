"""
A user without Telegram is a full user.

Someone who only uses the website has no telegram_chat_id. Everything that
is about them - whether they are active, what the coach writes for them,
what lands in their notifications - must work exactly as it does for a bot
user. Only the final step, which channel a message is sent to, may differ.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

import app.services.coach_events as ce
from app import tasks
from app.core import clock
from app.models.chat_message import CHANNEL_SYSTEM, ChatMessage
from app.models.coach_event import KIND_POST_WORKOUT
from app.models.garmin_account import GarminAccount
from app.models.notification import Notification
from app.services.account_lifecycle import AccountState, resolve_state, state_of


def test_a_web_only_user_can_be_active(session, make_user):
    me = make_user(telegram_chat_id=None)
    assert state_of(session, me) is AccountState.ACTIVE


def test_state_follows_the_account_not_the_channel(session, make_user):
    me = make_user(telegram_chat_id=None, linked=False)
    assert state_of(session, me) is AccountState.NEEDS_LINK

    session.add(GarminAccount(user_id=me.id, encrypted_token="x", disconnected_at=datetime.now(timezone.utc)))
    session.commit()
    assert state_of(session, me) is AccountState.DISCONNECTED


def test_terms_come_first_whatever_the_channel(session, make_user):
    me = make_user(telegram_chat_id=None, terms_accepted_at=None)
    assert state_of(session, me) is AccountState.NEEDS_TERMS


def test_the_bot_lookup_gives_the_same_answer(session, make_user):
    me = make_user()
    state, user = resolve_state(session, me.telegram_chat_id)
    assert user.id == me.id and state is state_of(session, me) is AccountState.ACTIVE


def test_an_unknown_chat_is_still_unknown(session):
    assert resolve_state(session, 424242) == (AccountState.UNKNOWN, None)


# --- what reaches them ---------------------------------------------------------

@pytest.fixture
def telegram():
    """Every way a message can reach Telegram, caught in one place."""
    with patch("app.services.delivery.send_telegram_message") as fake, \
         patch.object(ce, "send_telegram_message", new=fake), \
         patch.object(tasks, "send_telegram_message", new=fake):
        yield fake


def _notifications(session, user):
    return session.exec(select(Notification).where(Notification.user_id == user.id)).all()


def test_a_web_only_user_gets_the_daily_summary_in_notifications(session, make_user, telegram):
    me = make_user(telegram_chat_id=None)
    with patch.object(tasks, "generate_daily_summary", return_value="☀️ סיכום"):
        tasks.send_daily_summary_task(me.id)

    telegram.assert_not_called()
    [row] = _notifications(session, me)
    assert row.text == "☀️ סיכום"


def test_a_telegram_user_still_gets_it_in_both_places(session, make_user, telegram):
    me = make_user()
    with patch.object(tasks, "generate_daily_summary", return_value="☀️ סיכום"):
        tasks.send_daily_summary_task(me.id)

    telegram.assert_called_once()
    assert telegram.call_args.args[0] == me.telegram_chat_id
    assert len(_notifications(session, me)) == 1


def test_the_coachs_message_reaches_a_web_only_user_and_the_coachs_memory(session, make_user, telegram, monkeypatch):
    monkeypatch.setitem(ce.COMPOSERS, KIND_POST_WORKOUT, ce.Composer(lambda s, u, e: "ריצה יפה!", uses_ai=False))
    me = make_user(telegram_chat_id=None)
    event = ce.record_event(session, me.id, KIND_POST_WORKOUT, "post_workout:1", {"activity_id": 1})

    assert ce.deliver(session, event.id) == "sent"

    telegram.assert_not_called()
    # In the coach's memory, so "why?" on the website finds what it said...
    [said] = session.exec(select(ChatMessage).where(ChatMessage.user_id == me.id)).all()
    assert (said.role, said.content, said.channel) == ("assistant", "ריצה יפה!", CHANNEL_SYSTEM)
    # ...and in the inbox the website shows.
    assert len(_notifications(session, me)) == 1


def test_dispatchers_include_web_only_users(session, make_user, monkeypatch):
    monkeypatch.setattr(tasks.settings, "anthropic_api_key", "test-key")
    hour = clock.now_local().hour
    web, bot = make_user(telegram_chat_id=None, daily_summary_hour=hour), make_user(daily_summary_hour=hour)

    with patch.object(tasks.send_daily_summary_task, "apply_async") as queued:
        tasks.dispatch_daily_summaries()

    assert {c.kwargs["args"][0] for c in queued.call_args_list} == {web.id, bot.id}
