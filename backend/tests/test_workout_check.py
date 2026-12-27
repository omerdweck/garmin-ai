"""
Were the conditions kept? One planned workout, one performed one, a verdict.
What was not measured must never be read as a failure.
"""

import pytest

from app.services.workout_check import Performed, check
from app.services.workout_schema import SPORTS, parse_workout
from tests.workout_examples import EXAMPLES


def workout(sport="running", steps=(), **extra):
    parsed, errors = parse_workout({"sport": sport, "name": "x", "steps": list(steps), **extra})
    assert not errors, errors
    return parsed


def step(kind="interval", meters=None, seconds=None, **target):
    end = {"end": "distance", "meters": meters} if meters else {"end": "time", "seconds": seconds}
    return {"kind": kind, **end, **({"target": target} if target else {})}


def lap(meters=0, seconds=0, hr=None, power=None, cadence=None):
    return {"meters": meters, "seconds": seconds, "avg_hr": hr, "power": power, "cadence": cadence}


def at_pace(meters, per_km, **kw):
    return lap(meters, meters / 1000 * per_km, **kw)


def of(result, what):
    return next(c for c in result["checks"] if c["what"] == what)


EASY5 = workout(steps=[step(meters=5000, type="pace", low=350, high=380)])
SIX_BY_800 = workout(steps=[
    step("warmup", seconds=600),
    {"kind": "repeat", "times": 6, "steps": [
        step(meters=800, type="pace", low=275, high=285), step("recovery", seconds=120)]},
])


def intervals(paces, warmup=600):
    laps = [lap(1600, warmup)]
    for pace in paces:
        laps += [at_pace(800, pace), lap(250, 120)]
    return Performed(meters=sum(x["meters"] for x in laps), seconds=sum(x["seconds"] for x in laps), laps=laps)


# --- one steady run ---------------------------------------------------------------

def test_as_planned():
    result = check(EASY5, Performed(meters=5050, seconds=5050 * .36))
    assert result["verdict"] == "met"


def test_longer_than_planned_is_more_not_a_failure():
    result = check(EASY5, Performed(meters=6000, seconds=6000 * .365))
    assert result["verdict"] == "more"
    assert of(result, "distance") == {"what": "distance", "planned": 5000, "actual": 6000, "status": "more"}


def test_an_easy_run_done_too_fast_did_not_keep_the_conditions():
    result = check(EASY5, Performed(meters=5000, seconds=5000 * .32))
    assert result["verdict"] == "not_met"
    assert of(result, "pace")["status"] == "harder"


@pytest.mark.parametrize("per_km, verdict", [(345, "met"), (344, "not_met"), (385, "met"), (386, "not_met")])
def test_five_seconds_of_grace_either_side(per_km, verdict):
    assert check(EASY5, Performed(meters=5000, seconds=5 * per_km))["verdict"] == verdict


def test_shorter_is_partial_and_barely_started_is_not_met():
    assert check(EASY5, Performed(meters=4000, seconds=4000 * .36))["verdict"] == "partial"
    assert check(EASY5, Performed(meters=1500, seconds=1500 * .36))["verdict"] == "not_met"


def test_the_kilometres_the_watch_marks_by_itself_are_one_step():
    laps = [at_pace(1000, 360) for _ in range(5)]
    assert check(EASY5, Performed(meters=5000, seconds=1800, laps=laps))["verdict"] == "met"


# --- intervals ----------------------------------------------------------------------

def test_every_repetition_in_range():
    result = check(SIX_BY_800, intervals([280] * 6))
    assert result["verdict"] == "met" and of(result, "repetitions")["actual"] == 6


def test_the_last_two_repetitions_slowed_down():
    result = check(SIX_BY_800, intervals([280, 278, 281, 284, 292, 295]))
    assert result["verdict"] == "partial"
    assert of(result, "pace") == {
        "what": "pace", "met": 4, "of": 6, "harder": 0, "easier": 2, "status": "easier", "low": 275, "high": 285}
    assert [s["status"] for s in result["segments"] if s["kind"] == "interval"] == ["met"] * 4 + ["easier"] * 2


def test_stopped_after_four_repetitions():
    result = check(SIX_BY_800, intervals([280] * 4))
    assert result["verdict"] == "partial"
    assert of(result, "repetitions") == {"what": "repetitions", "planned": 6, "actual": 4, "status": "less"}


def test_laps_that_do_not_fit_the_steps_are_not_a_failure():
    # Ran the session without following it on the watch: plain kilometre laps.
    laps = [at_pace(1000, 330) for _ in range(9)]
    result = check(SIX_BY_800, Performed(meters=9000, seconds=2970, laps=laps))
    assert result["verdict"] != "not_met"
    assert "laps_do_not_fit" in result["notes"] and result["segments"] == []


def test_one_lap_for_the_whole_run_says_nothing_about_repetitions():
    result = check(SIX_BY_800, Performed(meters=8000, seconds=2700, laps=[lap(8000, 2700)]))
    assert "laps_do_not_fit" in result["notes"]
    assert not any(c["what"] == "repetitions" for c in result["checks"])


# --- heart rate, power, cadence -------------------------------------------------------

ZONES = [{"zone": z, "low": low} for z, low in enumerate((95, 114, 133, 152, 171), 1)]
ZONE2 = workout("cardio", [step(seconds=1800, type="heart_rate_zone", zone=2)])


@pytest.mark.parametrize("hr, status", [(125, "met"), (135, "met"), (136, "harder"), (111, "met"), (110, "easier")])
def test_heart_rate_zone_with_three_beats_of_grace(hr, status):
    # Zone 2 is 114-132.
    result = check(ZONE2, Performed(seconds=1800, avg_hr=hr, zones=ZONES))
    assert of(result, "heart_rate")["status"] == status


@pytest.mark.parametrize("missing", [{"zones": ZONES}, {"avg_hr": 125}])
def test_without_a_heart_rate_or_zones_nobody_can_tell(missing):
    result = check(ZONE2, Performed(seconds=1800, **missing))
    assert result["verdict"] == "unknown"
    assert of(result, "heart_rate")["status"] == "unknown"
    assert of(result, "duration")["status"] == "met"  # what was measured is still said


def test_heart_rate_of_a_short_repetition_is_not_judged():
    # It takes the heart a couple of minutes to show the effort.
    short = workout(steps=[{"kind": "repeat", "times": 4, "steps": [
        step(seconds=60, type="heart_rate", low=165, high=180), step("recovery", seconds=60)]}])
    laps = [lap(300, 60, hr=140), lap(150, 60, hr=150)] * 4
    result = check(short, Performed(meters=1800, seconds=480, laps=laps))
    assert of(result, "heart_rate")["status"] == "unknown"


def test_power_in_percent_of_ftp():
    ride = workout("cycling", [step(seconds=1200, type="power_ftp_pct", low=88, high=94)])
    assert check(ride, Performed(seconds=1200, avg_power=230), ftp=250)["verdict"] == "met"
    assert check(ride, Performed(seconds=1200, avg_power=180), ftp=250)["verdict"] == "not_met"
    assert check(ride, Performed(seconds=1200, avg_power=230))["verdict"] == "unknown"  # no FTP
    assert check(ride, Performed(seconds=1200), ftp=250)["verdict"] == "unknown"        # no power meter


def test_cadence():
    run = workout(steps=[step(seconds=1200, type="cadence", low=170, high=180)])
    assert check(run, Performed(seconds=1200, avg_cadence=165))["verdict"] == "met"
    assert check(run, Performed(seconds=1200, avg_cadence=150))["verdict"] == "not_met"


# --- the other sports --------------------------------------------------------------------

SWIM = workout("swimming", [
    step("warmup", meters=300),
    {"kind": "repeat", "times": 4, "steps": [step(meters=100), step("rest", seconds=20)]},
], pool_length_m=25)


def test_a_pool_swim_with_its_rests():
    laps = [lap(300, 400)] + [lap(100, 110), lap(0, 20)] * 4
    result = check(SWIM, Performed(meters=700, seconds=840, laps=laps))
    assert result["verdict"] == "met" and of(result, "repetitions")["actual"] == 4


def test_a_swim_cut_short():
    laps = [lap(300, 400)] + [lap(100, 110), lap(0, 20)] * 2
    result = check(SWIM, Performed(meters=500, seconds=660, laps=laps))
    assert result["verdict"] == "partial" and of(result, "distance")["status"] == "less"


SQUAT_PLANK = workout("strength", [
    {"kind": "exercise", "exercise": "Barbell Back Squat", "sets": 4, "reps": 6, "weight_kg": 80, "rest_seconds": 120},
])


def sets(n, reps=6, kg=80.0, category="SQUAT"):
    return [{"setType": "ACTIVE", "repetitionCount": reps, "weight": kg * 1000 if kg else None,
             "exercises": [{"category": category, "name": None, "probability": 99}]},
            {"setType": "REST", "duration": 120}] * n


def test_strength_as_planned():
    result = check(SQUAT_PLANK, Performed(seconds=1500, sets=sets(4)))
    assert result["verdict"] == "met"
    assert of(result, "sets") == {"what": "sets", "planned": 4, "actual": 4, "status": "met"}


def test_strength_one_set_short_and_lighter():
    result = check(SQUAT_PLANK, Performed(seconds=1500, sets=sets(3, kg=70)))
    assert result["verdict"] == "partial"
    assert of(result, "weight")["status"] == "less" and of(result, "weight")["exercise"] == "Barbell Back Squat"


def test_strength_heavier_is_more():
    assert check(SQUAT_PLANK, Performed(seconds=1500, sets=sets(4, kg=90)))["verdict"] == "more"


def test_strength_without_recorded_weights_or_with_an_exercise_the_watch_mistook():
    no_weight = check(SQUAT_PLANK, Performed(seconds=1500, sets=sets(4, kg=None)))
    assert no_weight["verdict"] == "met" and of(no_weight, "weight")["status"] == "unknown"
    mistaken = check(SQUAT_PLANK, Performed(seconds=1500, sets=sets(4, category="LUNGE")))
    assert mistaken["verdict"] == "met" and of(mistaken, "reps")["status"] == "unknown"


def test_strength_with_no_sets_recorded():
    assert check(SQUAT_PLANK, Performed(seconds=1500))["verdict"] == "unknown"


def test_by_duration():
    yoga = workout("yoga", [step("other", seconds=1800)])
    assert check(yoga, Performed(seconds=1850))["verdict"] == "met"
    assert check(yoga, Performed(seconds=1200))["verdict"] == "partial"


def test_a_workout_entered_by_hand_is_judged_by_its_amount_only():
    result = check(EASY5, Performed(meters=5000, seconds=1500, manual=True))
    assert result["verdict"] == "met" and "manual" in result["notes"]
    assert not any(c["what"] == "pace" for c in result["checks"])


@pytest.mark.parametrize("sport", SPORTS)
@pytest.mark.parametrize("done", [
    Performed(), Performed(seconds=1800), Performed(meters=0, seconds=0, avg_hr=0, laps=[lap()], sets=[], zones=[{}]),
    Performed(meters=5000, seconds=1800, laps=[lap(None, None)] * 3, sets=[{}, {"exercises": [{}], "setType": "ACTIVE"}]),
])
def test_missing_data_never_crashes_and_nothing_measured_is_unknown(sport, done):
    parsed, _ = parse_workout(EXAMPLES[sport])
    result = check(parsed, done)
    if done == Performed():
        assert result["verdict"] == "unknown"


def test_an_average_with_the_rests_in_it_is_not_held_against_the_pace():
    # 10 x 100 m exactly on 1:47 per 100 m, but no laps: only totals are known.
    swim = workout("swimming", [
        {"kind": "repeat", "times": 10, "steps": [step(meters=100, type="pace", low=1050, high=1090), step("rest", seconds=20)]},
    ], pool_length_m=25)
    result = check(swim, Performed(meters=1000, seconds=1070 + 200))
    assert result["verdict"] == "unknown" and of(result, "pace")["status"] == "unknown"
