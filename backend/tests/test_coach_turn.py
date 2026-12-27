"""
One coach turn per user at a time, whichever channel asked.

These use the real Redis, like the sync-lock tests: a lock is only as good
as the store holding it.
"""

from unittest.mock import patch

import pytest

from app.core.config import settings
from app.models.chat_message import CHANNEL_TELEGRAM, CHANNEL_WEB
from app.models.usage_event import UsageEvent
from app.services import coach_turn
from app.services.sync_lock import coach_lock
from app.services.usage_limits import QuotaExceeded, check_quota, usage_in_tokens, usage_line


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
    me = make_user(monthly_cost_limit_usd=0)

    with pytest.raises(QuotaExceeded):
        coach_turn.run_coach_turn(me.id, "היי", channel=CHANNEL_WEB)

    fake_coach.assert_not_called()
    lock = coach_lock(me.id)
    assert lock.acquire(blocking=False), "a refused turn must not keep the lock"
    lock.release()


def _spend(session, user, usd, calls=1):
    for _ in range(calls):
        session.add(UsageEvent(user_id=user.id, kind="chat", model="m", cost_usd=usd / calls, cache_write_tokens=1))
    session.commit()


def test_the_limit_is_the_cost_and_a_personal_one_wins(session, make_user):
    default = settings.member_monthly_limit_usd
    usual, raised = make_user(), make_user(monthly_cost_limit_usd=default + 5)
    for user in (usual, raised):
        _spend(session, user, default + 1)

    with pytest.raises(QuotaExceeded):
        check_quota(session, usual)
    check_quota(session, raised)

    _spend(session, raised, 4)
    with pytest.raises(QuotaExceeded):
        check_quota(session, raised)


def test_the_number_of_messages_is_not_limited(session, make_user):
    me = make_user(daily_message_limit=1)  # left over from the old quota
    _spend(session, me, 0.5, calls=60)
    check_quota(session, me)


def test_a_member_sees_the_quota_in_tokens(session, make_user):
    rate = settings.tokens_per_usd
    me, blocked = make_user(monthly_cost_limit_usd=5.0), make_user(monthly_cost_limit_usd=0)
    _spend(session, me, 1.25)
    use = usage_in_tokens(session, me)
    assert (use["limit"], use["used"], use["left"], use["blocked"]) == (5 * rate, 1.25 * rate, 3.75 * rate, False)
    assert use["renews"].endswith("-01")
    assert f"{int(3.75 * rate):,}" in usage_line(session, me)

    # Nothing left exactly when the coach stops answering.
    _spend(session, me, 4)
    assert usage_in_tokens(session, me)["left"] == 0
    with pytest.raises(QuotaExceeded):
        check_quota(session, me)
    assert usage_in_tokens(session, blocked)["blocked"] is True
