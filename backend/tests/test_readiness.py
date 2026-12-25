"""
The readiness snapshot: the pure verdict first (literal numbers in), then the
loader against the test database, then the manual-workout load estimate.
"""

from datetime import date, datetime, timedelta

import pytest

from app.models.activity import SOURCE_MANUAL
from app.models.daily_metric import DailyMetric
from app.models.metric_alert import MetricBaseline
from app.services import readiness as r
from app.services.manual_activity import estimated_load

TODAY = date(2026, 12, 15)


def days_back(values: list) -> dict:
    """[oldest, ..., today] -> {date: value}, skipping None (watch not worn)."""
    n = len(values)
    return {TODAY - timedelta(days=n - 1 - i): v for i, v in enumerate(values) if v is not None}


def flat(fitness: float, fatigue: float, days: int = 10) -> list[tuple[float, float, float]]:
    return [(fitness, fatigue, fitness - fatigue)] * days


def run(**overrides) -> dict:
    args = dict(
        today=TODAY,
        fitness_series=flat(50, 50),
        estimated_share=None,
        hrv=days_back([55] * 7),
        rhr=days_back([50] * 7),
        sleep=days_back([480] * 7),
        hrv_base=r.BaselineIn(55, 4),
        rhr_base=r.BaselineIn(50, 2),
        sleep_target=480,
        garmin={},
        hrv_std_factor=0.5,
        rhr_delta=5,
    )
    args.update(overrides)
    return r.assess(**args)


def codes(snapshot: dict) -> set[str]:
    return {f["code"] for f in snapshot["flags"]}


# --- verdict ------------------------------------------------------------------

def test_an_ordinary_day_is_normal():
    s = run()
    assert s["verdict"]["level"] == "normal"
    assert s["flags"] == []


def test_fresh_with_nothing_wrong_is_a_push_day():
    s = run(fitness_series=flat(50, 35))  # form +15
    assert s["load"]["zone"] == "fresh"
    assert s["verdict"]["level"] == "push"


def test_low_hrv_alone_means_easy():
    s = run(hrv=days_back([48] * 7))  # 55 - 0.5*4 = 53 is the line
    assert codes(s) == {"hrv_low"}
    assert s["hrv"]["diff_pct"] == pytest.approx(-12.7, abs=0.1)
    assert s["verdict"]["level"] == "easy"


def test_two_body_signals_mean_rest():
    s = run(hrv=days_back([48] * 7), rhr=days_back([50] * 6 + [57]))
    assert codes(s) == {"hrv_low", "rhr_high"}
    assert s["verdict"]["level"] == "rest"


def test_one_major_and_two_minor_mean_rest():
    s = run(
        fitness_series=flat(50, 85),  # form -35: high load
        sleep=days_back([400] * 6 + [300]),  # 80 min a night short, and a very short night
    )
    assert codes(s) == {"load_high", "sleep_debt", "short_night"}
    assert s["verdict"]["level"] == "rest"


def test_a_single_minor_flag_does_not_change_the_day():
    s = run(sleep=days_back([480] * 6 + [360]))
    assert codes(s) == {"short_night"}
    assert s["verdict"]["level"] == "normal"


def test_no_data_at_all_gives_no_verdict():
    s = run(fitness_series=[], hrv={}, rhr={}, sleep={})
    assert s["verdict"] is None


# --- the parts ---------------------------------------------------------------

def test_sleep_debt_counts_only_the_shortfall_against_the_personal_target():
    # Long nights do not pay back short ones: debt is what was missed.
    s = run(sleep=days_back([420, 540, 420, 480, None, 420, 450]), sleep_target=480)
    assert s["sleep"]["debt_minutes_7d"] == 60 + 60 + 60 + 30
    assert s["sleep"]["nights"] == 6


def test_a_lower_target_means_less_debt_for_the_same_nights():
    nights = days_back([420] * 7)
    assert run(sleep=nights, sleep_target=480)["sleep"]["debt_minutes_7d"] == 420
    assert run(sleep=nights, sleep_target=420)["sleep"]["debt_minutes_7d"] == 0


def test_hrv_needs_three_nights_and_a_baseline():
    assert run(hrv=days_back([None] * 5 + [50, 50]))["hrv"] is None
    assert run(hrv_base=None)["hrv"] is None


def test_resting_hr_older_than_two_days_is_ignored():
    assert run(rhr=days_back([60, None, None, None]))["rhr"] is None


def test_ramp_is_fitness_gained_over_the_last_week():
    series = [(40.0 + i, 40.0, float(i)) for i in range(15)]  # +1 fitness a day
    s = run(fitness_series=series)
    assert s["load"]["ramp_7d"] == 7.0
    assert "ramp_fast" in codes(s)  # 7 points on a base of 47 is over 10%


def test_a_small_ramp_on_a_tiny_base_is_not_flagged():
    series = [(2.0 + 0.5 * i, 2.0, 0.0) for i in range(15)]  # +3.5 in a week
    assert "ramp_fast" not in codes(run(fitness_series=series))


def test_garmin_context_drops_missing_values():
    s = run(garmin={"readiness_score": 71, "readiness_level": None})
    assert s["garmin"] == {"readiness_score": 71}


@pytest.mark.parametrize("form,zone", [(-31, "high"), (-30, "building"), (-10, "balanced"), (5, "balanced"), (6, "fresh")])
def test_zone_edges(form, zone):
    assert r.load_zone(form) == zone


# --- manual workout load -----------------------------------------------------

def test_estimated_load_grows_with_effort_and_time():
    hour = 3600
    assert estimated_load(hour, 5) == pytest.approx(56.25)
    assert estimated_load(hour, 10) == pytest.approx(100)
    assert estimated_load(2 * hour, 5) == pytest.approx(112.5)
    assert estimated_load(hour, None) == estimated_load(hour, 5)  # entered before the question existed
    assert estimated_load(0, 9) == 0


# --- loading from the database -----------------------------------------------

def test_snapshot_reads_the_athletes_own_numbers(session, make_user, make_activity):
    user = make_user(sleep_target_minutes=420)
    for i in range(7):
        d = TODAY - timedelta(days=i)
        session.add(DailyMetric(user_id=user.id, date=d, avg_hrv=45, resting_heart_rate=50, sleep_duration_minutes=400))
    session.add(MetricBaseline(user_id=user.id, metric="avg_hrv", mean=55, std=4, samples=28,
                               window_start=TODAY - timedelta(days=35), window_end=TODAY - timedelta(days=8)))
    session.commit()
    make_activity(user, start_time=datetime(2026, 12, 10, 7), raw_json={"activityTrainingLoad": 80.0})
    make_activity(user, start_time=datetime(2026, 12, 12, 7), source=SOURCE_MANUAL, duration_seconds=3600,
                  perceived_effort=10, raw_json=None)

    s = r.snapshot(session, user.id, TODAY)

    assert s["sleep"]["target_minutes"] == 420
    assert s["sleep"]["debt_minutes_7d"] == 7 * 20
    assert s["hrv"]["status"] == "low"
    assert s["rhr"] is None  # no resting-HR baseline yet
    # The manual hour at maximal effort counted (estimated 100) beside Garmin's 80.
    assert s["load"]["estimated_share_7d"] == pytest.approx(100 / 180, abs=0.01)
    assert s["verdict"]["level"] == "easy"


def test_snapshot_defaults_to_eight_hours(session, make_user):
    user = make_user()
    session.add(DailyMetric(user_id=user.id, date=TODAY, sleep_duration_minutes=450))
    session.commit()
    assert r.snapshot(session, user.id, TODAY)["sleep"]["target_minutes"] == 480


# --- the coach sees the same snapshot -------------------------------------------


def test_the_coach_tool_returns_the_snapshot(session, make_user):
    import json

    from app.core import clock
    from app.core.claude_client import _execute_tool

    me = make_user(sleep_target_minutes=420)
    out = json.loads(_execute_tool(session, me, "get_readiness_today", {}))
    assert out == json.loads(json.dumps(r.snapshot(session, me.id, clock.today())))
    assert out["sleep"] is None or out["sleep"]["target_minutes"] == 420


# --- the Today card -------------------------------------------------------------


def test_the_card_has_a_row_per_known_part_and_flags_what_is_off():
    snap = r.assess(
        today=TODAY,
        fitness_series=[(50.0, 85.0, -35.0)],
        estimated_share=0.0,
        hrv={},
        rhr={},
        sleep={TODAY - timedelta(days=i): 300.0 for i in range(7)},
        hrv_base=None,
        rhr_base=None,
        sleep_target=480,
        garmin={},
        hrv_std_factor=0.5,
        rhr_delta=5,
    )
    card = r.card(snap)
    assert [row["key"] for row in card["rows"]] == ["load", "sleep"]  # no HRV data: no HRV row
    assert all(row["bad"] for row in card["rows"])
    assert card["level"] == "rest"
    assert card["reasons"]
    assert card["estimated"] is False


def test_no_verdict_means_no_card():
    assert r.card({"verdict": None}) is None


# --- Garmin's score decides ---------------------------------------------------------


@pytest.mark.parametrize("score, level", [
    (1, "rest"), (24, "rest"), (25, "easy"), (28, "easy"), (49, "easy"), (50, "normal"), (74, "normal"), (75, "push"), (100, "push"),
])
def test_the_verdict_follows_garmins_score_and_its_edges(score, level):
    # Our own numbers say an ordinary day; they no longer outvote the score.
    s = run(garmin={"readiness_score": score})
    assert (s["verdict"]["level"], s["verdict"]["source"]) == (level, "garmin")
    assert ("garmin_readiness" in codes(s)) == (score < 50)


def test_a_low_score_is_the_first_reason_on_the_card():
    card = r.card(run(garmin={"readiness_score": 28}))
    assert card["title"] == "עדיף יום קל" and "28" in card["reasons"][0]


def test_a_good_score_stands_even_with_a_flag_of_ours():
    s = run(garmin={"readiness_score": 80}, fitness_series=flat(50, 85))
    assert s["verdict"]["level"] == "push" and codes(s) == {"load_high"}


def test_without_a_score_our_numbers_decide():
    s = run(fitness_series=flat(50, 85))
    assert (s["verdict"]["level"], s["verdict"]["source"]) == ("easy", "ours")


def test_yesterdays_score_does_not_speak_for_today(session, make_user):
    from app.services import dashboard_stats

    user = make_user()
    session.add(DailyMetric(user_id=user.id, date=TODAY - timedelta(days=1), training_readiness_score=28, sleep_duration_minutes=480))
    session.commit()
    assert dashboard_stats.today(session, user.id, TODAY)["readiness_score"] is None
    session.add(DailyMetric(user_id=user.id, date=TODAY, training_readiness_score=28, sleep_duration_minutes=480))
    session.commit()
    out = dashboard_stats.today(session, user.id, TODAY)
    assert (out["readiness_score"], out["readiness"]["level"]) == (28, "easy")
    assert "ציון המוכנות נמוך (28)" in out["coach_line"]
