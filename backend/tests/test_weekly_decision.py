"""Saturday's rules, one at a time. No database, no AI."""

import pytest

from app.services.weekly_adjust import Item, adjust, intensity
from app.services.weekly_decision import ADAPT, ADVANCE, CONTINUE, EASE, NO_INFO, Decision, Progress, Signals, Week, decide
from app.services.program_week import minutes_of
from app.services.workout_schema import parse_workout
from tests.test_training_program import INTERVALS, SQUATS, run

UP = Progress("race_estimate", 3220, 3170, 0.0155, 0.015)
DOWN = Progress("race_estimate", 3170, 3220, -0.0158, 0.015)
SLOWER = Progress("speed_per_beat", 1, 0.95, -0.05, 0.03)
WEEK = Week(200)
HRV = (("hrv_low", "HRV"),)


def signals(**given):
    return Signals(**{"performed_minutes": 200, "recovery_good": True, **given})


@pytest.mark.parametrize("given, kind, reason", [
    ({}, CONTINUE, "steady"),
    ({"missing": "no_metrics"}, NO_INFO, "no_metrics"),
    # Up needs the sport itself and a body that recovered.
    ({"progress": (UP,)}, ADVANCE, "progress"),
    ({"key_good": 3}, ADVANCE, "progress"),
    ({"key_good": 2}, CONTINUE, "steady"),
    ({"progress": (UP,), "recovery_good": False}, CONTINUE, "steady"),
    ({"progress": (UP, SLOWER)}, CONTINUE, "steady"),
    ({"progress": (UP,), "key_bad": 1}, CONTINUE, "steady"),
    ({"progress": (UP,), "load_ratio": 1.4}, CONTINUE, "steady"),
    # Down: one sign is noise, two are not, and a warning needs no second.
    ({"progress": (DOWN,)}, CONTINUE, "steady"),
    ({"progress": (DOWN, SLOWER)}, EASE, "level"),
    ({"progress": (DOWN,), "key_bad": 2}, EASE, "level"),
    ({"load_ratio": 1.5}, CONTINUE, "steady"),
    ({"body_warnings": HRV, "recovery_good": False}, EASE, "body:hrv_low"),
    ({"body_warnings": HRV, "progress": (UP,), "missed": (1, 1)}, EASE, "body:hrv_low"),
    # Two runs of three, once: neither good nor bad.
    ({"missed": (1, 0)}, CONTINUE, "steady"),
    ({"missed": (1, 0), "progress": (UP,)}, ADVANCE, "progress"),
    ({"missed": (1, 1)}, ADAPT, "fewer"),
    ({"missed": (2, 1)}, CONTINUE, "steady"),
    ({"missed": (1, 1), "progress": (DOWN,)}, CONTINUE, "steady"),
    ({"extras": (1, 0)}, CONTINUE, "steady"),
    ({"extras": (1, 1)}, ADAPT, "include_extra"),
    ({"extras": (1, 1), "recovery_good": False}, CONTINUE, "steady"),
    ({"extra_before_bad_key": True}, ADAPT, "order"),
    ({"extras": (1, 1), "progress": (UP,)}, ADAPT, "include_extra"),
])
def test_one_decision(given, kind, reason):
    found = decide(signals(**given), WEEK)
    assert (found.kind, found.reason) == (kind, reason)


def test_after_an_increase_two_quiet_weeks_but_easing_is_always_open():
    assert decide(signals(progress=(UP,)), WEEK, recent_increase=True).kind == CONTINUE
    assert decide(signals(body_warnings=HRV), WEEK, recent_increase=True).kind == EASE


def test_no_step_up_into_a_recovery_week_and_no_easing_of_an_easy_one():
    assert decide(signals(progress=(UP,)), Week(200, easier_than_this=True)).kind == CONTINUE
    found = decide(signals(body_warnings=HRV), Week(140))
    assert (found.kind, found.reason) == (CONTINUE, "easy_week_ahead")


def test_turned_down_is_not_offered_again():
    assert decide(signals(progress=(UP,)), WEEK, turned_down=frozenset({"progress"})).kind == CONTINUE
    assert decide(signals(missed=(1, 1)), WEEK, turned_down=frozenset({"progress"})).kind == ADAPT


# --- limits ----------------------------------------------------------------------------

POWER = {"sport": "cycling", "name": "Ride", "steps": [
    {"kind": "interval", "end": "time", "seconds": 1200, "target": {"type": "power", "low": 200, "high": 220}}]}
SWIM = {"sport": "swimming", "name": "Swim", "pool_length_m": 25, "steps": [
    {"kind": "interval", "end": "distance", "meters": 1000, "target": {"type": "pace", "low": 1100, "high": 1200}}]}


def first_target(spec):
    steps = spec["steps"]
    step = next(s for item in steps for s in item.get("steps", [item]) if s.get("kind") == "interval")
    return step["target"]["low"], step["target"]["high"]


def test_one_step_harder_or_easier_and_no_more():
    assert first_target(intensity(INTERVALS, True)) == (280, 290)
    assert first_target(intensity(INTERVALS, False)) == (290, 300)
    assert first_target(intensity(SWIM, True)) == (1080, 1180)  # 2 seconds per 100 m
    low, high = first_target(intensity(POWER, True))
    assert 200 < low <= 206 and 220 < high <= 226.6
    assert intensity(SQUATS, True)["steps"][0]["weight_kg"] == 82.5
    light = {**SQUATS, "steps": [{**SQUATS["steps"][0], "weight_kg": 20}]}
    assert 20 < intensity(light, True)["steps"][0]["weight_kg"] <= 21
    assert intensity(run(5), True) is None  # nothing to change in a free run


def week():
    return [Item(1, 1, "key", INTERVALS), Item(2, 3, "other", SQUATS), Item(3, 5, "long", run(10, "Long")), Item(4, 6, "easy", run(5, "Easy"))]


def specs(adjusted):
    return [i.spec for i in adjusted.items]


def test_a_step_up_changes_one_key_workout_and_the_long_one():
    regular = minutes_of([i.spec for i in week()])
    out = adjust(Decision(ADVANCE, "progress"), week(), regular)
    assert first_target(out.items[0].spec) == (280, 290) and out.items[2].spec["steps"][0]["meters"] == 11000
    assert out.items[1].spec == SQUATS and out.items[3].spec == run(5, "Easy")
    assert minutes_of(specs(out)) <= regular * 1.10 and len(out.lines) == 2


def test_volume_is_measured_from_what_was_performed():
    regular = minutes_of([i.spec for i in week()])
    out = adjust(Decision(ADVANCE, "progress"), week(), round(regular * 0.7))
    assert out.items[2].spec == run(10, "Long")  # no room: only the pace moves


@pytest.mark.parametrize("reason, lasting", [("body:hrv_low", False), ("level", True)])
def test_easier_is_shorter_and_slower(reason, lasting):
    regular = minutes_of([i.spec for i in week()])
    out = adjust(Decision(EASE, reason), week(), round(regular * 0.8))
    assert minutes_of(specs(out)) < regular * 0.92 and first_target(out.items[0].spec) == (290, 300)
    assert out.lasting is lasting


def test_fewer_workouts_keep_the_key_one():
    out = adjust(Decision(ADAPT, "fewer"), week(), 200, missed=1, missed_names=frozenset({"Legs"}))
    assert [i.spec["name"] for i in out.items] == ["Intervals", "Long", "Easy"]
    assert [i.role for i in adjust(Decision(ADAPT, "fewer"), week(), 200, missed=9).items] == ["key"]


@pytest.mark.parametrize("sport", ["cycling", "swimming", "yoga", "hiit", "other"])
def test_an_extra_joins_inside_what_they_already_do(sport):
    regular = minutes_of([i.spec for i in week()])
    extra = {"sport": sport, "name": "Extra", "minutes": 40, "day": 0}
    out = adjust(Decision(ADAPT, "include_extra"), week(), regular + 40, extra=extra)
    assert out is None and parse_workout({"sport": sport, "name": "x", "steps": [{"kind": "other", "end": "time", "seconds": 600}]})[0] is None or (
        out.items[-1].id is None and out.items[-1].day == 0 and minutes_of(specs(out)) <= (regular + 40) * 1.10)


def test_the_key_workout_moves_away_from_the_extra():
    out = adjust(Decision(ADAPT, "order"), week(), 200, extra={"day": 0})
    key = out.items[0]
    assert key.day != 1 and key.day not in (3, 5, 6) and key.day - 1 not in (0, 3, 5, 6)


def test_the_week_handed_in_is_never_changed():
    mine = week()
    for decision in (Decision(ADVANCE, "progress"), Decision(EASE, "level"), Decision(EASE, "body:x")):
        adjust(decision, mine, 300)
    assert mine == week()
