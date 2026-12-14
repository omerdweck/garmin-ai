"""
One coach turn per user at a time, whichever channel asked.

These use the real Redis, like the sync-lock tests: a lock is only as good
as the store holding it.
"""

from unittest.mock import patch

import pytest

from app.models.chat_message import CHANNEL_TELEGRAM, CHANNEL_WEB
from app.services import coach_turn
from app.services.sync_lock import coach_lock
from app.services.usage_limits import QuotaExceeded


@pytest.fixture
def fake_coach():
    with patch.object(coach_turn, "chat_with_coach", return_value=("תשובה", set())) as fake:
        yield fake


@pytest.fixture
def no_wait(monkeypatch):
    # The real wait is 90 seconds; a test only needs to know it gives up.
    monkeypatch.setattr(coach_turn, "COACH_LOCK_WAIT_SECONDS", 0.2)


def test_a_turn_runs_and_reaches_the_coach_with_its_channel(session, make_user, fake_coach):
    me = make_user()

    reply, tools = coach_turn.run_coach_turn(me.id, "היי", channel=CHANNEL_WEB)

    assert reply == "תשובה" and tools == set()
    _, user, text = fake_coach.call_args.args
    assert user.id == me.id and text == "היי"
    assert fake_coach.call_args.kwargs["channel"] == CHANNEL_WEB


def test_a_second_question_while_the_first_is_answered_gives_up(session, make_user, fake_coach, no_wait):
    me = make_user()
    first = coach_lock(me.id)  # the website's turn, still running elsewhere
    assert first.acquire(blocking=False)
    try:
        with pytest.raises(coach_turn.CoachBusy):
            coach_turn.run_coach_turn(me.id, "ועוד שאלה", channel=CHANNEL_TELEGRAM)
        fake_coach.assert_not_called()
    finally:
        first.release()


def test_other_users_are_never_held_up(session, make_user, fake_coach, no_wait):
    me, other = make_user(), make_user()
    busy = coach_lock(other.id)
    assert busy.acquire(blocking=False)
    try:
        coach_turn.run_coach_turn(me.id, "היי")
    finally:
        busy.release()
    fake_coach.assert_called_once()


def test_the_lock_is_released_when_the_turn_fails(session, make_user, fake_coach):
    me = make_user()
    fake_coach.side_effect = RuntimeError("Claude fell over")

    with pytest.raises(RuntimeError):
        coach_turn.run_coach_turn(me.id, "היי")

    # Free again at once - not only after the 25-minute safety expiry.
    lock = coach_lock(me.id)
    assert lock.acquire(blocking=False)
    lock.release()


def test_the_quota_is_checked_before_the_coach_is_called(session, make_user, fake_coach):
    me = make_user(daily_message_limit=0)

    with pytest.raises(QuotaExceeded):
        coach_turn.run_coach_turn(me.id, "היי", channel=CHANNEL_WEB)

    fake_coach.assert_not_called()
    lock = coach_lock(me.id)
    assert lock.acquire(blocking=False), "a refused turn must not keep the lock"
    lock.release()
