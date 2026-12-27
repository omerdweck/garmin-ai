"""The workout log: what was done, the plan it fulfilled, one row each."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.core import clock
from app.models.activity import SOURCE_MANUAL
from app.models.workout_result import WorkoutResult
from app.services import workout_log, workouts
from app.services.manual_activity import create_manual_activity, delete_manual_activity
from app.services.workout_schema import parse_workout
from app.services.workout_stats import _rows

SUN = date(2026, 12, 20)
MON, WED = SUN + timedelta(days=1), SUN + timedelta(days=3)


@pytest.fixture(autouse=True)
def at():
    with patch("app.core.clock._now_utc") as now:
        def _set(day, hour=5):  # UTC; Israel is two hours ahead in December
            now.return_value = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
        _set(SUN)
        yield _set


@pytest.fixture
def plan(session):
    def _plan(user, km=5, day=MON, approve=True, sport="running", **extra):
        workout, errors = parse_workout({
            "sport": sport, "name": f"{km}K", "date": day.isoformat(),
            "steps": [{"kind": "interval", "end": "distance", "meters": int(km * 1000)}], **extra,
        })
        assert not errors
        row = workouts.save_workout(session, user.id, workout)
        row.created_at = clock.now_utc()  # the model's own default reads the real clock
        session.add(row)
        session.commit()
        return workouts.plan_workout(session, user.id, row.id, day) if approve else row
    return _plan


@pytest.fixture
def ran(make_activity):
    ids = iter(range(1, 1000))

    def _ran(user, km=5, day=MON, hour=18, **fields):
        fields = {"garmin_activity_id": next(ids), "raw_json": {"activityTrainingLoad": 50}, **fields}
        return make_activity(user, distance_meters=km * 1000, duration_seconds=km * 360,
                             start_time=datetime(day.year, day.month, day.day, hour), **fields)
    return _ran


def test_planned_five_ran_six(session, make_user, plan, ran):
    me = make_user()
    row, run = plan(me, 5), ran(me, 6)
    result = workout_log.evaluate(session, run)
    assert (result.workout_id, result.method, result.verdict) == (row.id, "same_day", "more")
    told = workout_log.comparison(result)
    assert told["proposed"]["km"] == 5 and workout_log.performed_as_dict(run)["km"] == 6


def test_evaluating_again_keeps_one_row(session, make_user, plan, ran):
    me = make_user()
    plan(me)
    run = ran(me)
    first = workout_log.evaluate(session, run).id
    assert workout_log.evaluate(session, run).id == first
    assert len(session.exec(select(WorkoutResult)).all()) == 1


def test_a_workout_nobody_planned_is_logged_as_extra(session, make_user, ran):
    result = workout_log.evaluate(session, ran(make_user(), activity_type="tennis_v2"))
    assert (result.method, result.workout_id, result.verdict) == ("extra", None, None)
    assert workout_log.comparison(result) is None


def test_a_proposal_that_was_not_approved_is_not_a_plan(session, make_user, plan, ran):
    me = make_user()
    plan(me, approve=False)
    assert workout_log.evaluate(session, ran(me)).method == "extra"


def test_approved_only_after_the_run(session, make_user, plan, ran, at):
    me = make_user()
    at(MON, 17)  # 19:00 in Israel, an hour after the run
    plan(me)
    assert workout_log.evaluate(session, ran(me, hour=18)).method == "extra"


def test_edited_after_the_run_and_before_the_sync(session, make_user, plan, ran, at):
    me = make_user()
    row = plan(me, 5)
    at(MON, 20)
    longer, _ = parse_workout({"sport": "running", "name": "10K", "steps": [
        {"kind": "interval", "end": "distance", "meters": 10000}]})
    workouts.edit_workout(session, me, row.id, longer)
    result = workout_log.evaluate(session, ran(me, 5))
    assert result.verdict == "met" and workout_log.comparison(result)["proposed"]["km"] == 5


def test_the_plan_of_another_member_is_never_matched(session, make_user, plan, ran):
    plan(make_user())
    assert workout_log.evaluate(session, ran(make_user())).method == "extra"


def test_two_runs_on_one_day_and_one_plan(session, make_user, plan, ran):
    me = make_user()
    row = plan(me, 10)
    warmup, main = ran(me, 2, hour=17), ran(me, 10, hour=18)
    assert workout_log.evaluate(session, warmup).workout_id == row.id
    # The better fit takes the plan over, and the other becomes an extra.
    assert workout_log.evaluate(session, main).workout_id == row.id
    session.expire_all()
    assert workout_log.results_for(session, me.id, [warmup.id])[warmup.id].method == "extra"


def test_an_early_run_stands_in_only_until_the_real_one(session, make_user, plan, ran):
    me = make_user()
    row = plan(me, 5, day=WED)
    early = workout_log.evaluate(session, ran(me, 5, day=MON))
    assert (early.workout_id, early.method) == (row.id, "other_day")
    real = workout_log.evaluate(session, ran(me, 5, day=WED))
    session.refresh(early)
    assert (real.workout_id, real.method) == (row.id, "same_day")
    assert (early.workout_id, early.method, early.verdict) == (None, "extra", None)


def test_garmins_own_id_decides(session, make_user, plan, ran):
    me = make_user()
    plan(me, 5)
    sent = plan(me, 8, day=WED)
    sent.garmin_workout_id = 1234
    session.add(sent)
    session.commit()
    run = ran(me, 5, raw_json={"workoutId": 1234})
    result = workout_log.evaluate(session, run)
    assert (result.workout_id, result.method) == (sent.id, "garmin_id")


# --- corrected by the athlete -----------------------------------------------------------

def test_a_correction_survives_the_next_evaluation(session, make_user, plan, ran):
    me = make_user()
    row, run = plan(me), ran(me)
    workout_log.evaluate(session, run)
    assert workout_log.set_match(session, me.id, run.id, None).method == "corrected"
    assert workout_log.evaluate(session, run).workout_id is None
    assert workout_log.set_match(session, me.id, run.id, row.id).verdict == "met"


def test_a_correction_moves_the_plan_from_another_workout(session, make_user, plan, ran):
    me = make_user()
    row = plan(me, 5)
    first, second = ran(me, 5, hour=8), ran(me, 3, hour=18)
    workout_log.evaluate(session, first)
    workout_log.evaluate(session, second)
    assert workout_log.set_match(session, me.id, second.id, row.id).workout_id == row.id
    assert workout_log.results_for(session, me.id, [first.id])[first.id].workout_id is None


def test_a_correction_only_with_ones_own_approved_workouts(session, make_user, plan, ran):
    me, other = make_user(), make_user()
    run = ran(me)
    assert workout_log.set_match(session, me.id, run.id, plan(other).id) is None
    assert workout_log.set_match(session, me.id, run.id, plan(me, approve=False).id) is None
    assert workout_log.set_match(session, other.id, run.id, None) is None


# --- by hand, deleted, catching up ---------------------------------------------------------

def test_a_workout_entered_by_hand_is_logged_at_once_and_goes_with_it(session, make_user, plan, at):
    me = make_user()
    row = plan(me, 5)
    at(MON, 12)
    activity = create_manual_activity(session, me.id, "running", datetime(2026, 12, 21, 12), 30, 5000.0)
    result = workout_log.results_for(session, me.id, [activity.id])[activity.id]
    assert (result.workout_id, result.verdict) == (row.id, "met")
    assert activity.source == SOURCE_MANUAL
    assert delete_manual_activity(session, me.id, activity.id)
    assert session.exec(select(WorkoutResult)).all() == []


def test_catching_up_covers_what_has_no_result(session, make_user, ran, at):
    me = make_user()
    at(WED)
    recent, old = ran(me), ran(me, day=SUN - timedelta(days=30))
    workout_log.evaluate_pending(session, me.id)
    assert set(workout_log.results_for(session, me.id, [recent.id, old.id])) == {recent.id}


def test_the_next_workout_skips_what_was_already_done(session, make_user, plan, ran, at):
    me = make_user()
    plan(me, 5, day=MON)
    later = plan(me, 8, day=WED)
    run = ran(me)
    at(MON, 17)
    workout_log.evaluate(session, run)
    assert workout_log.next_approved(session, me.id, run.start_time).id == later.id


# --- the load of a workout Garmin didn't score ------------------------------------------------

def test_no_load_figure_is_an_estimate_not_a_rest_day(session, make_user, ran):
    me = make_user()
    ran(me, 5, raw_json={"activityTrainingLoad": 90.0}, max_heart_rate=190)
    ran(me, 5, day=WED, raw_json={}, avg_heart_rate=171)
    ran(me, 5, day=WED, raw_json={}, avg_heart_rate=114)
    scored, hard, easy = _rows(session, me.id, SUN, SUN + timedelta(days=6))
    assert scored.load == 90 and not scored.estimated
    assert hard.estimated and easy.estimated and hard.load > easy.load > 0


def test_who_sees_the_results(monkeypatch):
    monkeypatch.setattr(workout_log.settings, "admin_chat_id", 5)
    assert workout_log.checks_open(5) and not workout_log.checks_open(6) and not workout_log.checks_open(None)
    monkeypatch.setattr(workout_log.settings, "workout_checks_open", True)
    assert workout_log.checks_open(6)


def test_a_freed_plan_goes_to_the_other_recording(session, make_user, plan, ran, at):
    me = make_user()
    row = plan(me, 5)
    first, second = ran(me, 5, hour=8), ran(me, 5, hour=9)
    workout_log.evaluate(session, first)
    assert workout_log.evaluate(session, second).method == "extra"
    session.delete(first)
    session.commit()
    at(MON, 20)
    workout_log.evaluate_pending(session, me.id)
    assert workout_log.results_for(session, me.id, [second.id])[second.id].workout_id == row.id


def test_a_failing_log_never_reaches_the_sync(session, make_user, ran):
    me = make_user()
    run = ran(me)
    with patch.object(workout_log, "_pending", side_effect=RuntimeError("lock timeout")):
        workout_log.evaluate_pending(session, me.id)
    assert run.id  # the session is still usable
