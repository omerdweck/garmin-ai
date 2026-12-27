"""Saturday evening for an athlete with a program."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlmodel import select

import app.tasks as tasks
from app.core import claude_client
from app.models.notification import Notification
from app.models.training_program import ENDED
from app.services import program_phase, training_program, workout_log, workouts
from tests.test_training_program import INTERVALS, NEXT, PROGRAM, SQUATS, SUN, program, run

SAT = NEXT + timedelta(days=6)


@pytest.fixture(autouse=True)
def at():
    with patch("app.core.clock._now_utc") as now:
        def _set(day, hour=18):  # 20:00 in Israel
            now.return_value = datetime(day.year, day.month, day.day, hour, 25, tzinfo=timezone.utc)
        _set(SUN)
        yield _set


@pytest.fixture
def me(session, make_user, monkeypatch):
    user = make_user(weekly_summary_day=3, weekly_summary_hour=20)
    monkeypatch.setattr(workout_log.settings, "admin_chat_id", user.telegram_chat_id)
    row = training_program.propose(session, user.id, program())
    training_program.approve(session, user.id, row.id)
    return user


@pytest.fixture
def sent():
    with patch("app.services.delivery.send_telegram_message") as telegram, patch.object(tasks, "_sync_before_review"):
        yield telegram


def dispatched(at, day, hour=18):
    at(day, hour)
    with patch.object(tasks.saturday_review_task, "apply_async") as review, \
            patch.object(tasks.send_weekly_summary_task, "apply_async") as summary, \
            patch.object(tasks.settings, "anthropic_api_key", "k"):
        tasks.dispatch_weekly_summaries()
    return [c.kwargs["args"][0] for c in review.call_args_list], [c.kwargs["args"][0] for c in summary.call_args_list]


def week(session, user, sunday):
    return [r.name for r in workouts.scheduled_between(session, user.id, sunday, sunday + timedelta(days=6))]


def test_the_summary_moves_to_saturday_only_for_a_program(session, me, make_user, at):
    other = make_user(weekly_summary_day=3, weekly_summary_hour=20)
    wednesday = NEXT + timedelta(days=3)
    assert dispatched(at, wednesday) == ([], [other.id])
    assert dispatched(at, SAT) == ([me.id], [])
    assert dispatched(at, SAT, hour=15) == ([], [])


def test_next_week_is_ready_even_without_the_ai(session, me, sent, at):
    at(SAT)
    tasks.saturday_review_task(me.id)
    assert week(session, me, NEXT + timedelta(weeks=1)) == ["Intervals", "Legs", "Long"]
    assert "השבוע הבא מוכן" in sent.call_args.args[1]


def test_running_twice_sends_once(session, me, sent, at):
    at(SAT)
    tasks.saturday_review_task(me.id)
    tasks.saturday_review_task(me.id)
    assert sent.call_count == 1
    assert len(week(session, me, NEXT + timedelta(weeks=1))) == 3


def _answers(*weeks):
    return [SimpleNamespace(content=[SimpleNamespace(type="tool_use", id="t", name="set_week", input={"workouts": w})]) for w in weeks]


def test_a_new_phase_gets_a_week_of_its_own(session, me, at):
    at(NEXT + timedelta(days=20))  # the Saturday before week 4, where "build" begins
    new = [{"day": 1, "role": "key", "workout": INTERVALS}, {"day": 3, "role": "other", "workout": SQUATS},
           {"day": 5, "role": "long", "workout": run(9, "Goal pace")}]
    too_much = [*new[:2], {"day": 5, "role": "long", "workout": run(30)}]
    with patch.object(claude_client, "_client"), patch.object(claude_client, "_call_claude", side_effect=_answers(too_much, new)) as call:
        tasks.weekly_review.prepare_week(session, me, training_program.active(session, me.id))
    assert "allows about" in str(call.call_args.kwargs["messages"][-1])  # told what was wrong, and asked again
    assert week(session, me, NEXT + timedelta(weeks=3)) == ["Intervals", "Legs", "Goal pace"]


def test_a_new_phase_without_the_ai_goes_on_with_the_last_week(session, me, at):
    at(NEXT + timedelta(days=20))
    with patch.object(claude_client, "_client", side_effect=claude_client.ClaudeNotConfiguredError):
        tasks.weekly_review.prepare_week(session, me, training_program.active(session, me.id))
    assert week(session, me, NEXT + timedelta(weeks=3)) == ["Intervals", "Legs", "Long"]


def test_at_the_monthly_limit_saturday_goes_on_without_the_ai(session, me, sent, at):
    at(NEXT + timedelta(days=20))  # a new phase and a summary: both would ask the AI
    with patch.object(tasks, "limit_reached", return_value=True), \
            patch.object(program_phase, "limit_reached", return_value=True), \
            patch.object(tasks.settings, "anthropic_api_key", "k"), \
            patch.object(claude_client, "_client"), patch.object(claude_client, "_call_claude") as call:
        tasks.saturday_review_task(me.id)
    call.assert_not_called()
    assert week(session, me, NEXT + timedelta(weeks=3)) == ["Intervals", "Legs", "Long"]
    assert "השבוע הבא מוכן" in sent.call_args_list[0].args[1]


def test_within_a_phase_the_ai_is_not_asked(session, me, at):
    at(SAT)
    with patch.object(program_phase, "write_week") as write:
        tasks.weekly_review.prepare_week(session, me, training_program.active(session, me.id))
    write.assert_not_called()


def test_after_the_goals_week_the_program_ends(session, me, sent, at):
    row = training_program.active(session, me.id)
    at(date.fromisoformat(PROGRAM["goal"]["target_date"]))
    tasks.saturday_review_task(me.id)
    session.refresh(row)
    assert row.status == ENDED and "הסתיימה" in sent.call_args.args[1]
    assert session.exec(select(Notification)).one().kind == "weekly_report"


def test_running_past_midnight_still_prepares_the_week_that_starts(session, me, at):
    at(NEXT + timedelta(weeks=1), hour=0)  # Sunday, 02:25 in Israel
    tasks.weekly_review.prepare_week(session, me, training_program.active(session, me.id))
    assert week(session, me, NEXT + timedelta(weeks=1)) == ["Intervals", "Legs", "Long"]
    assert week(session, me, NEXT + timedelta(weeks=2)) == []


def test_a_saturday_that_never_ran_is_made_up_on_sunday_morning(session, me, at):
    sunday = NEXT + timedelta(weeks=1)
    with patch.object(tasks.saturday_review_task, "delay") as review:
        dispatched(at, sunday, hour=5)
        review.assert_called_once_with(me.id)
        tasks.weekly_review.prepare_week(session, me, training_program.active(session, me.id))
        dispatched(at, sunday, hour=5)
        assert review.call_count == 1
