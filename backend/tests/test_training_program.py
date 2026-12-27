"""A goal, the weeks that lead to it, and what lands on the calendar."""

import copy
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.core.claude_client import _execute_tool
from app.models.training_program import ACTIVE, ENDED, TrainingProgram
from app.models.workout import STATUS_PLANNED, StoredWorkout
from app.services import account_lifecycle, coach_memory, program_view, training_program, web_chat, workout_log, workouts
from app.services.program_week import minutes_of, scaled
from app.services.training_history import history
from app.services.workout_changes import origin_of

SUN = date(2026, 12, 20)
NEXT = SUN + timedelta(days=7)


@pytest.fixture(autouse=True)
def at():
    with patch("app.core.clock._now_utc") as now:
        def _set(day, hour=8):
            now.return_value = datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)
        _set(SUN)
        yield _set


@pytest.fixture
def me(make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(workout_log.settings, "admin_chat_id", user.telegram_chat_id)
    return user


def run(km, name="Run", target=None):
    return {"sport": "running", "name": name, "steps": [
        {"kind": "interval", "end": "distance", "meters": km * 1000, **({"target": target} if target else {})}]}


INTERVALS = {"sport": "running", "name": "Intervals", "steps": [
    {"kind": "warmup", "end": "time", "seconds": 600},
    {"kind": "repeat", "times": 4, "steps": [
        {"kind": "interval", "end": "distance", "meters": 400, "target": {"type": "pace", "low": 285, "high": 295}},
        {"kind": "recovery", "end": "time", "seconds": 90}]},
    {"kind": "cooldown", "end": "time", "seconds": 300}]}
SQUATS = {"sport": "strength", "name": "Legs", "steps": [
    {"kind": "exercise", "exercise": "Barbell Back Squat", "sets": 4, "reps": 5, "weight_kg": 80}]}

PROGRAM = {
    "goal": {"type": "time_over_distance", "title": "10 ק\"מ ב־50 דקות", "sport": "running",
             "target_date": "2027-02-06", "distance_m": 10000, "target_seconds": 3000},
    "realistic": True, "assessment": "אתה קרוב ליעד, וצריך בעיקר נפח קבוע.",
    "phases": [
        {"name": "base", "weekly_volume": [100, 110, 90], "workouts_per_week": 3, "focus": "נפח קל וקבוע", "key_workout": "4x400"},
        {"name": "build", "weekly_volume": [115, 125], "workouts_per_week": 3, "focus": "קצב יעד", "key_workout": "5x1000"},
        {"name": "taper", "weekly_volume": [70], "workouts_per_week": 3, "focus": "רעננות", "key_workout": "קצר בקצב יעד"},
    ],
    "checkpoints": [{"week": 4, "test": "5 ק\"מ על זמן"}],
    "week_one": [
        {"day": 1, "role": "key", "workout": INTERVALS},
        {"day": 3, "role": "other", "workout": SQUATS},
        {"day": 5, "role": "long", "workout": run(8, "Long")},
    ],
}


def program(**changes):
    return {**copy.deepcopy(PROGRAM), **changes}


def call(session, user, name, **data):
    return json.loads(_execute_tool(session, user, name, data))


@pytest.fixture
def active(session, me):
    row = training_program.propose(session, me.id, program())
    return training_program.approve(session, me.id, row.id)


def calendar(session, user, sunday=NEXT):
    return workouts.scheduled_between(session, user.id, sunday, sunday + timedelta(days=6))


# --- the outline ---------------------------------------------------------------

def test_a_good_outline_waits_for_approval_and_changes_nothing_yet(session, me):
    assert call(session, me, "propose_training_program", **program())["saved"] is True
    row = training_program.proposed(session, me.id)
    assert (row.starts_on, row.weeks) == (NEXT, 6)
    assert training_program.active(session, me.id) is None and calendar(session, me) == []
    assert "10 ק\"מ" in program_view.describe(row)


@pytest.mark.parametrize("change, expected", [
    ({"goal": {**PROGRAM["goal"], "target_date": "2027-03-06"}}, "is week 10"),
    ({"goal": {k: v for k, v in PROGRAM["goal"].items() if k != "target_seconds"}}, "needs target_seconds"),
    ({"phases": [{**PROGRAM["phases"][0], "weekly_volume": [100, 130, 90]}, *PROGRAM["phases"][1:]]}, "more than 10%"),
    ({"phases": [{**PROGRAM["phases"][0], "weekly_volume": [90, 95, 90]}, *PROGRAM["phases"][1:]]}, "first week is 100"),
    ({"phases": [*PROGRAM["phases"][:2], {**PROGRAM["phases"][2], "name": "specific"}]}, "taper"),
    ({"week_one": PROGRAM["week_one"][:2]}, "workouts_per_week 3"),
    ({"week_one": [*PROGRAM["week_one"][:2], {"day": 5, "role": "long", "workout": run(40)}]}, "really did 0"),
    ({"week_one": [*PROGRAM["week_one"][:2], {"day": 5, "role": "long", "workout": {"sport": "running"}}]}, "workout 3"),
    ({"user_id": 1}, "user_id"),
])
def test_what_is_wrong_is_said_and_nothing_is_saved(session, me, change, expected):
    answer = call(session, me, "propose_training_program", **program(**change))
    assert answer["saved"] is False and expected in " ".join(answer["errors"])
    assert session.exec(select(TrainingProgram)).first() is None


def test_a_long_road_needs_checkpoints(session, me):
    phases = [{**PROGRAM["phases"][0], "weekly_volume": [100] * 9}, {**PROGRAM["phases"][2]}]
    goal = {**PROGRAM["goal"], "target_date": "2027-03-06"}
    answer = call(session, me, "propose_training_program", **program(goal=goal, phases=phases, checkpoints=[]))
    assert "checkpoint" in answer["errors"][0]


def test_week_one_starts_from_everything_really_performed(session, me, make_activity):
    for week in range(4):  # 200 minutes a week on a bike nobody planned
        make_activity(me, activity_type="cycling", duration_seconds=200 * 60, distance_meters=80_000,
                      start_time=datetime(2026, 12, 19, 8) - timedelta(weeks=week))
    heavy = [*PROGRAM["week_one"][:2], {"day": 5, "role": "long", "workout": run(20)}]
    assert call(session, me, "propose_training_program", **program(week_one=heavy))["saved"] is True
    assert training_program.proposed(session, me.id).starting_point["by_sport"]["cycling"]["minutes_per_week"] == 200


@pytest.mark.parametrize("goal", [
    {"type": "distance", "sport": "cycling", "distance_m": 100_000},
    {"type": "strength", "sport": "strength", "exercise": "Barbell Back Squat", "weight_kg": 100, "reps": 5},
    {"type": "consistency", "sport": "yoga", "workouts_per_week": 4},
    {"type": "time_over_distance", "sport": "swimming", "distance_m": 1500, "target_seconds": 1800},
])
def test_goals_in_every_sport(session, me, goal):
    full = {**goal, "title": "המטרה שלי", "target_date": "2027-02-06"}
    assert call(session, me, "propose_training_program", **program(goal=full))["saved"] is True


# --- approval -------------------------------------------------------------------

def test_one_approval_puts_the_first_week_on_the_calendar_as_proposed(session, me, active):
    rows = calendar(session, me)
    assert [(r.scheduled_for, r.name, r.status) for r in rows] == [
        (NEXT + timedelta(days=1), "Intervals", STATUS_PLANNED), (NEXT + timedelta(days=3), "Legs", STATUS_PLANNED),
        (NEXT + timedelta(days=5), "Long", STATUS_PLANNED)]
    assert {tuple(origin_of(session, r)["origin"]) for r in rows} == {("as_proposed",)}
    session.refresh(me)
    assert me.training_goal == PROGRAM["goal"]["title"]


def test_approving_twice_does_it_once(session, me, active):
    assert training_program.approve(session, me.id, active.id) is None
    assert len(calendar(session, me)) == 3


def test_someone_else_cannot_approve_reject_or_see_it(session, me, make_user):
    row = training_program.propose(session, me.id, program())
    other = make_user()
    assert training_program.approve(session, other.id, row.id) is None
    assert training_program.reject(session, other.id, row.id) is False
    assert web_chat.pending_cards(session, other.id) == []
    assert training_program.proposed(session, me.id).id == row.id


def test_approved_late_the_missed_weeks_are_dropped_and_the_goal_date_stays(session, me, at):
    row = training_program.propose(session, me.id, program())
    at(NEXT + timedelta(days=15))
    row = training_program.approve(session, me.id, row.id)
    assert row.starts_on == NEXT + timedelta(weeks=2) and row.weeks == 4
    assert training_program.week_of(row, date(2027, 2, 6))["phase"] == "taper"


def test_a_new_program_takes_the_old_ones_place(session, me, active):
    moved = calendar(session, me)[0]
    workouts.plan_workout(session, me.id, moved.id, NEXT + timedelta(days=2))
    row = training_program.propose(session, me.id, program())
    assert row.version == 2 and training_program.active(session, me.id).id == active.id
    training_program.approve(session, me.id, row.id)
    session.refresh(active)
    assert active.status == ENDED and training_program.active(session, me.id).id == row.id
    # What the athlete moved by hand is theirs, and stays.
    assert session.get(StoredWorkout, moved.id).status == STATUS_PLANNED
    assert len([r for r in calendar(session, me) if r.id != moved.id]) == 3


def test_the_website_shows_it_and_approves_it(session, me):
    row = training_program.propose(session, me.id, program())
    card = web_chat.pending_cards(session, me.id)[0]
    assert card["buttons"][0]["action"] == "program_approve"
    web_chat.act_on_card(session, me.id, "program_approve", proposal_id=card["proposal_id"])
    session.refresh(row)
    assert row.status == ACTIVE and web_chat.pending_cards(session, me.id) == []
    with pytest.raises(web_chat.CardError):
        web_chat.act_on_card(session, me.id, "program_discard", proposal_id=card["proposal_id"])


# --- week by week -----------------------------------------------------------------

def test_the_weeks_follow_the_outline(active):
    phases = [training_program.week_of(active, NEXT + timedelta(weeks=n)) for n in range(-1, 7)]
    assert phases[0] is None and phases[7] is None
    assert [(p["week"], p["phase"], p["volume"]) for p in phases[1:7]] == [
        (1, "base", 100), (2, "base", 110), (3, "base", 90), (4, "build", 115), (5, "build", 125), (6, "taper", 70)]
    assert [p["first_of_phase"] for p in phases[1:7]] == [True, False, False, True, False, True]


def test_a_week_is_saved_once_and_manual_changes_survive(session, me, active, at):
    at(NEXT + timedelta(days=6))
    second = NEXT + timedelta(weeks=1)
    rows = training_program.save_week(session, active, second)
    workouts.discard_draft(session, me.id, rows[1].id)
    assert len(training_program.save_week(session, active, second)) == 3
    assert [r.name for r in calendar(session, me, second)] == ["Intervals", "Long"]


def test_a_day_that_already_has_that_sport_is_left_alone(session, me, at, active):
    from app.services.workout_schema import parse_workout
    second = NEXT + timedelta(weeks=1)
    mine = workouts.save_workout(session, me.id, parse_workout(run(5, "Mine"))[0])
    workouts.plan_workout(session, me.id, mine.id, second + timedelta(days=5))
    training_program.save_week(session, active, second)
    assert [r.name for r in calendar(session, me, second)] == ["Intervals", "Legs", "Mine"]


@pytest.mark.parametrize("spec, factor, check", [
    (run(8), 1.1, lambda s: s["steps"][0]["meters"] == 8800),
    (run(8), 0.7, lambda s: s["steps"][0]["meters"] == 5600),
    (INTERVALS, 1.5, lambda s: s["steps"][1]["times"] == 6 and s["steps"][0]["seconds"] == 600),
    (SQUATS, 0.7, lambda s: s["steps"][0]["sets"] == 3 and s["steps"][0]["weight_kg"] == 80),
    ({"sport": "swimming", "name": "Swim", "pool_length_m": 25, "steps": [{"kind": "interval", "end": "distance", "meters": 1000}]},
     1.07, lambda s: s["steps"][0]["meters"] % 25 == 0 and s["steps"][0]["meters"] == 1075),
])
def test_volume_scales_and_intensity_does_not(spec, factor, check):
    assert check(scaled(spec, factor))


def test_a_new_template_may_not_outgrow_the_outline(session, active):
    week = training_program.week_of(active, NEXT + timedelta(weeks=3))
    heavy = [*PROGRAM["week_one"][:2], {"day": 5, "role": "long", "workout": run(25)}]
    assert "outline allows" in training_program.set_template(session, active, heavy, week)[0]
    fine = [*PROGRAM["week_one"][:2], {"day": 5, "role": "long", "workout": run(9)}]
    assert training_program.set_template(session, active, fine, week) == []
    assert minutes_of([i["spec"] for i in training_program.regular_week(active, NEXT + timedelta(weeks=3))]) == minutes_of([i["workout"] for i in fine])


# --- what the coach knows ------------------------------------------------------------

def test_the_program_is_in_memory_and_ends_only_when_asked(session, me, active, at):
    at(NEXT)
    text = coach_memory.memory_block(session, me.id)
    goal = json.loads(text[text.index("{"):])["goal"]["program"]
    assert goal["this_week"]["phase"] == "base" and goal["next_checkpoint"]["week"] == 4
    assert call(session, me, "end_training_program") == {"ended": True}
    assert calendar(session, me) == [] and training_program.active(session, me.id) is None


def test_closed_to_everyone_else(session, me, make_user):
    other = make_user()
    for tool in ("get_training_history", "get_training_program", "end_training_program", "propose_training_program"):
        assert "error" in call(session, other, tool, **(program() if tool.startswith("propose") else {}))


def test_deleting_the_account_takes_it_along(session, me, active):
    account_lifecycle.delete_user_completely(session, me.id)
    assert session.exec(select(TrainingProgram)).first() is None


def test_a_goal_is_suggested_once_a_month(session, me, make_activity):
    make_activity(me)
    coach_memory._redis().delete(f"coach-goal-hint:{me.id}")
    assert "may_suggest_a_goal" in coach_memory.memory_block(session, me.id)
    assert "may_suggest_a_goal" not in coach_memory.memory_block(session, me.id)


# --- history ------------------------------------------------------------------------------

def test_history_by_month(session, me, make_activity, make_user):
    from app.models.daily_metric import DailyMetric
    other = make_user()
    for day in range(1, 13):
        make_activity(me, start_time=datetime(2026, 11, day, 8), distance_meters=5000, duration_seconds=1800, raw_json={"activityTrainingLoad": 50})
    make_activity(other, start_time=datetime(2026, 11, 3, 8), distance_meters=99_000)
    for day in range(1, 5):
        session.add(DailyMetric(user_id=me.id, date=date(2026, 11, day), sleep_duration_minutes=420, vo2_max=45))
    session.commit()
    found = history(session, me.id, "month", 3, SUN)["periods"]
    assert [p["from"] for p in found] == ["2026-11-01"]  # months with nothing at all are not lines
    november = found[0]
    assert november["training"]["running"] == {"workouts": 12, "hours": 6.0, "km": 60.0, "km_per_week": 14.0,
                                               "longest_km": 5.0, "pace_seconds_per_km": 360}
    assert "body_average" not in november  # four measured nights are not a month
    assert november["vo2_max_last"] == 45 and "fitness_at_end" not in november


def test_history_is_bounded(session, me, make_activity):
    make_activity(me, start_time=datetime(2024, 1, 1, 8))
    make_activity(me, start_time=datetime(2026, 12, 20, 8))
    found = history(session, me.id, "week", 500, SUN)["periods"]
    assert len(found) == 1 and found[0]["partial"] is True and found[0]["fitness_at_end"] >= 0
