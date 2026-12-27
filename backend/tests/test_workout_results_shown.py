"""What the athlete and the coach see of the workout log - and who doesn't yet."""

import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import app.tasks as tasks
from app.core import clock
from app.core.claude_client import _execute_tool
from app.models.coach_event import KIND_POST_WORKOUT
from app.services import dashboard_stats, post_workout, web_planner, workout_log, workouts
from app.services.activity_detail import DETAIL_VERSION
from app.services.anomaly_message import upcoming_sessions
from app.services.coach_events import record_event
from app.services.plan_view import format_upcoming_week
from app.services.schedule import schedule_as_dict, week_schedule
from app.services.weekly_report import build_weekly_facts, format_weekly_facts
from app.services.workout_garmin import to_garmin
from app.services.workout_result_text import format_result
from app.services.workout_schema import parse_workout
from app.services.workout_view import describe

SUN = date(2026, 12, 20)
MON, TUE, WED, SAT = (SUN + timedelta(days=n) for n in (1, 2, 3, 6))


@pytest.fixture(autouse=True)
def at():
    with patch("app.core.clock._now_utc") as now:
        def _set(day, hour=5):
            now.return_value = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
        _set(SUN)
        yield _set


@pytest.fixture
def owner(make_user, monkeypatch):
    me = make_user()
    monkeypatch.setattr(workout_log.settings, "admin_chat_id", me.telegram_chat_id)
    return me


@pytest.fixture
def plan(session):
    def _plan(user, km=5, day=MON, low=350, high=380, name=None):
        workout, errors = parse_workout({"sport": "running", "name": name or f"{km}K", "date": day.isoformat(), "steps": [
            {"kind": "interval", "end": "distance", "meters": km * 1000, "target": {"type": "pace", "low": low, "high": high}}]})
        assert not errors
        row = workouts.save_workout(session, user.id, workout)
        row.created_at = clock.now_utc()
        session.add(row)
        return workouts.plan_workout(session, user.id, row.id, day)
    return _plan


@pytest.fixture
def ran(session, make_activity):
    ids = iter(range(1, 1000))

    def _ran(user, km=5, day=MON, per_km=360, **fields):
        activity = make_activity(
            user, garmin_activity_id=next(ids), distance_meters=km * 1000, duration_seconds=km * per_km,
            start_time=datetime(day.year, day.month, day.day, 8), raw_json={}, **fields)
        workout_log.evaluate(session, activity)
        return activity
    return _ran


def message(session, user, activity, note="כל הכבוד."):
    event = record_event(session, user.id, KIND_POST_WORKOUT, f"post_workout:{activity.id}", {"activity_id": activity.id})
    with patch.object(post_workout, "generate_post_workout_note", return_value=note) as ai:
        return post_workout.compose_post_workout(session, user, event), ai.call_args.args[2]


# --- after the workout --------------------------------------------------------------------

def test_the_message_says_what_was_planned_and_what_was_done(session, owner, plan, ran):
    plan(owner, 5)
    plan(owner, 8, day=WED, name="Long_run")
    text, facts = message(session, owner, ran(owner, 6))
    assert "יותר מהמתוכנן" in text and "תוכננו 5 ק\"מ, בוצעו 6 ק\"מ" in text
    assert "קצב: היעד 5:50-6:20, בפועל 6:00, בטווח" in text
    assert "האימון הבא" in text and "Longrun" in text
    assert facts["against_plan"]["verdict"] == "more" and facts["next_workout"]["name"] == "Long_run"


def test_an_extra_workout_is_named_as_one_only_to_someone_with_a_plan(session, owner, plan, ran):
    text, _ = message(session, owner, ran(owner))
    assert "אימון נוסף" not in text
    plan(owner, 8, day=WED)
    text, facts = message(session, owner, ran(owner, 3, day=MON))
    assert "אימון נוסף" in text and facts["against_plan"] == "extra"


def test_without_the_ai_the_comparison_still_goes_out(session, owner, plan, ran):
    plan(owner, 5)
    text, _ = message(session, owner, ran(owner, 5, per_km=300), note=None)
    assert "לא עמד בתנאים" in text and "מהר מהטווח" in text


def test_everyone_else_gets_the_message_they_know(session, owner, make_user, plan, ran):
    other = make_user()
    plan(other, 5)
    text, facts = message(session, other, ran(other, 6))
    assert "מהמתוכנן" not in text and "האימון הבא" not in text
    assert "against_plan" not in facts and "next_workout" not in facts


def test_not_measured_is_not_a_failure_in_words_either(session, owner, make_activity):
    workout, _ = parse_workout({"sport": "cardio", "name": "Z2", "date": MON.isoformat(), "steps": [
        {"kind": "interval", "end": "time", "seconds": 1800, "target": {"type": "heart_rate_zone", "zone": 2}}]})
    row = workouts.save_workout(session, owner.id, workout)
    row.created_at = clock.now_utc()
    workouts.plan_workout(session, owner.id, row.id, MON)
    activity = make_activity(owner, activity_type="elliptical", distance_meters=None, start_time=datetime(2026, 12, 21, 8))
    text = format_result(workout_log.evaluate(session, activity), activity, has_plan=True)
    assert "אי אפשר לדעת" in text and "דופק: לא נמדד" in text and "לא עמד" not in text


@pytest.mark.parametrize("case, waits", [
    ("fresh", True), ("laps are here", False), ("ten minutes passed", False), ("no plan", False), ("closed", False)])
def test_waiting_for_the_laps(session, owner, make_user, plan, ran, at, case, waits):
    user = make_user() if case == "closed" else owner
    if case != "no plan":
        plan(user)
    activity = ran(user, detail={"version": DETAIL_VERSION} if case == "laps are here" else None)
    at(MON, 7)
    event = record_event(session, user.id, KIND_POST_WORKOUT, "k", {"activity_id": activity.id})
    if case == "ten minutes passed":
        at(MON, 8)
    assert post_workout.waits_for_detail(session, event) is waits
    with patch.object(tasks, "deliver_coach_event", return_value="sent") as deliver, \
         patch.object(tasks.deliver_coach_event_task, "apply_async") as later:
        tasks.deliver_coach_event_task.run(event.id)
    assert (later.called, deliver.called) == (waits, not waits)


# --- the week ---------------------------------------------------------------------------------

def states(session, user):
    return {w.name: s for d in week_schedule(session, user.id) for w, s in d.planned}


def test_missed_only_once_the_week_is_over(session, owner, plan, ran, at):
    plan(owner, 5, day=MON)
    plan(owner, 8, day=TUE)
    ran(owner, 5)
    at(WED)
    assert states(session, owner) == {"5K": "done", "8K": "planned"}
    at(SAT + timedelta(days=1))
    assert {w.name: s for d in week_schedule(session, owner.id, -1) for w, s in d.planned} == {"5K": "done", "8K": "missed"}


def test_done_on_another_day_is_shown_once(session, owner, plan, ran, at):
    plan(owner, 5, day=TUE)
    run = ran(owner, 5, day=MON)
    at(WED)
    days = {d["date"]: d for d in web_planner.schedule(session, owner.id, 0)["days"]}
    planned = days[TUE.isoformat()]["planned"][0]
    assert planned["state"] == "done" and planned["activity"] is None
    assert [a["id"] for a in days[MON.isoformat()]["done"]] == [run.id]


def test_everyone_else_keeps_the_week_they_know(session, owner, make_user, plan, at):
    other = make_user()
    plan(other, 5, day=MON)
    at(WED)
    assert states(session, other) == {"5K": "missed"}
    assert "against_plan" not in json.dumps(schedule_as_dict(session, other.id))


def test_the_coach_sees_both_sides_the_origin_and_the_changes(session, owner, plan, ran, at):
    row = plan(owner, 5)
    moved = plan(owner, 8, day=TUE)
    workouts.plan_workout(session, owner.id, moved.id, WED, via="web")
    ran(owner, 6)
    ran(owner, 3, day=SUN)
    week = json.loads(_execute_tool(session, owner, "get_training_schedule", {}))
    days = {d["date"]: d for d in week["days"]}

    done = days[MON.isoformat()]["done"][0]
    assert done["km"] == 6 and done["against_plan"]["proposed"]["km"] == 5
    assert done["against_plan"]["workout_id"] == row.id and done["against_plan"]["verdict"] == "more"
    assert days[SUN.isoformat()]["done"][0]["against_plan"] == "extra"
    planned = days[WED.isoformat()]["planned"][0]
    assert planned["origin"] == ["changed_by_athlete"]
    assert planned["changed"] == [{"what": "date", "from": TUE.isoformat(), "to": WED.isoformat()}]
    assert [(c["what"], c["by"]) for c in week["changes_last_14_days"]] == [("moved", "user")]


def test_the_coach_records_a_correction(session, owner, make_user, plan, ran):
    plan(owner, 5)
    run = ran(owner, 5)
    answer = json.loads(_execute_tool(session, owner, "correct_workout_match", {"activity_id": run.id, "workout_id": None}))
    assert answer == {"saved": True, "against_plan": "extra"}
    stranger = json.loads(_execute_tool(session, make_user(), "correct_workout_match", {"activity_id": run.id, "workout_id": None}))
    assert stranger["saved"] is False
    assert json.loads(_execute_tool(session, owner, "correct_workout_match", {"activity_id": "x"}))["saved"] is False


# --- the weekly summary and alerts -----------------------------------------------------------------

def test_an_extra_run_does_not_cover_for_a_skipped_one(session, owner, plan, ran, at):
    plan(owner, 5, day=MON)
    plan(owner, 12, day=WED)
    ran(owner, 5, day=MON)
    ran(owner, 3, day=SUN)
    at(SAT)
    facts = build_weekly_facts(session, owner.id, SAT)
    assert facts["plan_adherence"] == {"running": {"planned": 2, "done": 1}}
    assert facts["extra_workouts"] == 1
    assert [w["result"] for w in facts["planned_workouts"]] == ["met", "not_done"]
    assert "1 מתוך 2" in format_weekly_facts(facts)


def test_an_alert_knows_the_workouts_ahead(session, owner, make_user, plan, ran):
    plan(owner, 5, day=MON)
    plan(owner, 8, day=TUE)
    ran(owner, 5)
    assert [s["title"] for s in upcoming_sessions(session, owner.id)] == ["8K"]
    other = make_user()
    plan(other)
    assert upcoming_sessions(session, other.id) == []


# --- a swim pace -----------------------------------------------------------------------------------------

def test_a_swim_pace_is_shown_per_100_and_sent_as_a_note():
    workout, errors = parse_workout({"sport": "swimming", "name": "S", "pool_length_m": 25, "steps": [
        {"kind": "interval", "end": "distance", "meters": 400, "target": {"type": "pace", "low": 1050, "high": 1100}}]})
    assert not errors
    assert "קצב 1:45-1:50 ל-100 מ'" in describe(workout)
    step = to_garmin(workout)["workoutSegments"][0]["workoutSteps"][0]
    assert step["targetType"]["workoutTargetTypeKey"] == "no.target" and "1:45-1:50" in step["description"]
    # A running pace by mistake.
    assert parse_workout({"sport": "swimming", "name": "S", "pool_length_m": 25, "steps": [
        {"kind": "interval", "end": "distance", "meters": 400, "target": {"type": "pace", "low": 105, "high": 110}}]})[0] is None


# --- workouts the log knows nothing about, and ones done early --------------------------------

def test_a_week_from_before_the_log_is_not_all_missed(session, owner, plan, make_activity, at):
    plan(owner, 5, day=MON)
    plan(owner, 8, day=TUE)
    run = make_activity(owner, start_time=datetime(2026, 12, 21, 8), raw_json={})  # never evaluated
    at(SAT + timedelta(days=15))
    week = week_schedule(session, owner.id, -3)
    assert {w.name: s for d in week for w, s in d.planned} == {"5K": "done", "8K": "missed"}
    done = [a for d in schedule_as_dict(session, owner.id, -3)["days"] for a in d["done"]]
    assert [a["activity_id"] for a in done] == [run.id] and "against_plan" not in done[0]


def test_a_workout_done_early_is_not_offered_again(session, owner, make_user, plan, ran, at):
    plan(owner, 5, day=TUE)
    plan(owner, 9, day=WED)
    ran(owner, 5, day=MON)
    at(TUE)
    home = dashboard_stats.today(session, owner.id, TUE)
    assert home["workouts"] == [] and home["next_workout"]["name"] == "9K"
    week = format_upcoming_week(session, owner.id)
    assert "5K" not in week and "9K" in week
