"""
A user without Telegram is a full user.

Someone who only uses the website has no telegram_chat_id. Everything that
is about them - whether they are active, what the coach writes for them,
what lands in their notifications - must work exactly as it does for a bot
user. Only the final step, which channel a message is sent to, may differ.
"""

from datetime import datetime, timezone

from app.models.garmin_account import GarminAccount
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
