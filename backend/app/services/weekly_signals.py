"""
Everything Saturday's decision is allowed to know, measured from the database
for one athlete as of one day. Reads only.
"""

import statistics
from datetime import date, timedelta
from typing import Callable, Optional

from sqlmodel import Session, col, select

from app.models.activity import Activity
from app.models.daily_metric import DailyMetric
from app.models.metric_alert import MetricAlert
from app.models.plan_session import week_index
from app.models.training_program import TrainingProgram
from app.models.workout_result import WorkoutResult
from app.services import anomaly_rules, goal_race, readiness, workout_log, workout_stats, workouts
from app.services.program_week import KEY
from app.services.weekly_decision import KEY_WORKOUTS, Progress, Signals
from app.services.workout_check import MET, MORE, NOT_MET, PARTIAL
from app.services.workout_match import activity_family
from app.services.workout_schema import SPORTS, resolve_exercise

WEEKS = 4
MIN_SIMILAR = 3        # workouts in each period, or there is no trend
MIN_MINUTES = 20
MEASURED_WITHIN_DAYS = 3
KEY_LOOKBACK_DAYS = 42

ESTIMATE_THRESHOLD = 0.015
# Starting values; tools/replay_weekly_review.py shows what they do to past weeks.
THRESHOLDS = {"running": 0.03, "walking": 0.03, "hiking": 0.03, "cycling": 0.03, "swimming": 0.015, "strength": 0.025}

BODY_FLAGS = ("hrv_low", "rhr_high", "load_high")
ALERTS = {
    anomaly_rules.RULE_HRV: ("hrv_low", "ה־HRV נמוך מהרגיל"), anomaly_rules.RULE_RHR: ("rhr_high", "הדופק במנוחה גבוה מהרגיל"),
    anomaly_rules.RULE_BODY_BATTERY: ("body_battery", "ה־Body Battery נמוך מהרגיל"), anomaly_rules.RULE_SLEEP: ("sleep", "השינה קצרה מהרגיל"),
}
RACE_COLUMNS = {
    "5k": DailyMetric.race_predict_5k_seconds, "10k": DailyMetric.race_predict_10k_seconds,
    "half": DailyMetric.race_predict_half_seconds, "marathon": DailyMetric.race_predict_marathon_seconds,
}


def _raw(activity: Activity, key: str) -> Optional[float]:
    value = (activity.raw_json or {}).get(key)
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def _speed(a: Activity) -> Optional[float]:
    return a.distance_meters / a.duration_seconds if a.distance_meters and a.duration_seconds else None


def _speed_per_beat(a: Activity) -> Optional[float]:
    speed = _speed(a)
    return speed / a.avg_heart_rate if speed and a.avg_heart_rate else None


def _power_per_beat(a: Activity) -> Optional[float]:
    # Speed on a bike is wind and hills; without a power meter there is nothing to compare.
    power = _raw(a, "avgPower")
    return power / a.avg_heart_rate if power and a.avg_heart_rate else None


def _best_lift(category: Optional[str]) -> Callable[[Activity], Optional[float]]:
    """The strongest set, as the weight it would mean for one repetition (Epley)."""
    def best(a: Activity) -> Optional[float]:
        lifts = [
            s["weight"] / 1000 * (1 + s["repetitionCount"] / 30)
            for s in (a.exercise_sets or {}).get("exerciseSets") or []
            if s.get("weight") and s.get("repetitionCount")
            and any(e.get("category") == category for e in s.get("exercises") or [])
        ]
        return max(lifts, default=None)
    return best


def _measure(sport: str, goal: dict) -> Optional[tuple[str, Callable[[Activity], Optional[float]]]]:
    if sport in ("running", "walking", "hiking"):
        return "speed_per_beat", _speed_per_beat
    if sport == "cycling":
        return "power_per_beat", _power_per_beat
    if sport == "swimming":
        return "swim_speed", _speed
    if sport == "strength" and goal.get("exercise"):
        return "best_lift", _best_lift((resolve_exercise(goal["exercise"]) or {}).get("category"))
    return None  # yoga, HIIT, tennis: nothing that can honestly be called progress


def measurable(goal: dict) -> bool:
    return _measure(goal.get("sport", ""), goal) is not None


def _similar(sport: str, activities: list[Activity], value: Callable) -> list[tuple[date, float]]:
    """Runs are compared with runs of the same kind: at the athlete's own median pace or slower."""
    mine = [a for a in activities if value(a) is not None and (sport == "strength" or (a.duration_seconds or 0) >= MIN_MINUTES * 60)]
    if sport == "running" and mine:
        median = statistics.median(_speed(a) for a in mine)
        mine = [a for a in mine if _speed(a) <= median]
    return [(a.start_time.date(), value(a)) for a in mine]


def _estimate(session: Session, user_id: int, column, day: date) -> Optional[float]:
    """Garmin's race estimate as it stood on `day`, if it was refreshed in the two weeks before."""
    return session.exec(
        select(column).where(
            DailyMetric.user_id == user_id, column.is_not(None), DailyMetric.date <= day, DailyMetric.date > day - timedelta(days=14)
        ).order_by(col(DailyMetric.date).desc())
    ).first()


def race_estimates(session: Session, user_id: int, goal: dict, today: date) -> Optional[tuple[float, float]]:
    """(four weeks ago, now) in seconds, at the goal's distance or 10K."""
    if goal.get("sport") != "running":
        return None
    column = RACE_COLUMNS[goal_race.prediction_key(goal.get("distance_m") or 0) or "10k"]
    before = _estimate(session, user_id, column, today - timedelta(days=7 * WEEKS))
    now = _estimate(session, user_id, column, today)
    return (before, now) if before and now else None


def progress(session: Session, user_id: int, goal: dict, today: date) -> tuple[Progress, ...]:
    found = []
    estimates = race_estimates(session, user_id, goal, today)
    if estimates:
        before, now = estimates
        found.append(Progress("race_estimate", before, now, (before - now) / before, ESTIMATE_THRESHOLD))
    sport = goal.get("sport", "")
    measure = _measure(sport, goal)
    if measure:
        name, value = measure
        middle = today - timedelta(days=7 * WEEKS)
        activities = [
            a for a in session.exec(
                select(Activity).where(
                    Activity.user_id == user_id, Activity.start_time >= today - timedelta(days=14 * WEEKS - 1),
                    Activity.start_time < today + timedelta(days=1),
                )
            ).all() if activity_family(a.activity_type) == sport
        ]
        values = _similar(sport, activities, value)
        old, new = [v for d, v in values if d <= middle], [v for d, v in values if d > middle]
        if len(old) >= MIN_SIMILAR and len(new) >= MIN_SIMILAR:
            before, now = statistics.mean(old), statistics.mean(new)
            found.append(Progress(name, before, now, (now - before) / before, THRESHOLDS[sport]))
    return tuple(found)


def _week_counts(session: Session, user_id: int, sunday: date) -> dict:
    """Of one Sunday-to-Saturday week: approved workouts not done, and workouts nobody planned."""
    last = sunday + timedelta(days=6)
    planned = workouts.scheduled_between(session, user_id, sunday, last)
    done = set(session.exec(
        select(WorkoutResult.workout_id).where(
            WorkoutResult.user_id == user_id, col(WorkoutResult.workout_id).in_([w.id for w in planned])
        )
    ).all())
    activities = session.exec(
        select(Activity).where(
            Activity.user_id == user_id, Activity.start_time >= sunday, Activity.start_time < last + timedelta(days=1)
        ).order_by(col(Activity.start_time))
    ).all()
    results = workout_log.results_for(session, user_id, [a.id for a in activities])
    extras = [
        a for a in activities
        # A walk to the shop is not training; it still counts as load.
        if a.id in results and results[a.id].workout_id is None and (a.duration_seconds or 0) >= MIN_MINUTES * 60
        and activity_family(a.activity_type) != "walking"
    ]
    return {"missed": [w for w in planned if w.id not in done], "extras": extras, "planned": planned,
            "activities": {a.id: a for a in activities}, "results": results}


def _keys(session: Session, user_id: int, today: date) -> tuple[int, int]:
    """(kept, not kept) of the last three key workouts performed. One that couldn't be judged is neither."""
    from app.models.workout import StoredWorkout

    verdicts = session.exec(
        select(WorkoutResult.verdict)
        .join(StoredWorkout, col(StoredWorkout.id) == col(WorkoutResult.workout_id))
        .join(Activity, col(Activity.id) == col(WorkoutResult.activity_id))
        .where(
            WorkoutResult.user_id == user_id, StoredWorkout.source == workouts.program_source(KEY),
            Activity.start_time >= today - timedelta(days=KEY_LOOKBACK_DAYS), Activity.start_time < today + timedelta(days=1),
        ).order_by(col(Activity.start_time).desc()).limit(KEY_WORKOUTS)
    ).all()
    return sum(v in (MET, MORE) for v in verdicts), sum(v in (PARTIAL, NOT_MET) for v in verdicts)


def _extra_before_bad_key(week: dict) -> bool:
    bad = [
        week["activities"][r.activity_id].start_time for w in week["planned"] if w.source == workouts.program_source(KEY)
        for r in week["results"].values() if r.workout_id == w.id and r.verdict in (PARTIAL, NOT_MET)
    ]
    return any(timedelta(0) < start - e.start_time and (start.date() - e.start_time.date()).days <= 1 for start in bad for e in week["extras"])


def _repeated_extra(this: dict, last: dict) -> Optional[dict]:
    """The sport added in both weeks, at its usual length, on the day it was done this week."""
    for activity in this["extras"]:
        sport = activity_family(activity.activity_type)
        same = [a for a in last["extras"] if activity_family(a.activity_type) == sport]
        if same and sport in SPORTS and sport != "strength":  # a strength workout needs exercises, not minutes
            minutes = round((activity.duration_seconds + same[0].duration_seconds) / 120)
            return {"sport": sport, "name": activity.activity_name or sport, "minutes": minutes, "day": week_index(activity.start_time.date())}
    return None


def collect(session: Session, user_id: int, program: TrainingProgram, today: date) -> tuple[Signals, dict]:
    """The signals, and what the proposal needs beside them: names missed, and a repeated extra."""
    sunday = today - timedelta(days=week_index(today))
    rows = workout_stats._rows(session, user_id, today - timedelta(days=7 * (WEEKS + 1) - 1), today)
    this_week = [r for r in rows if r.day > today - timedelta(days=7)]
    before = [r for r in rows if r.day <= today - timedelta(days=7)]
    measured = session.exec(
        select(DailyMetric.id).where(
            DailyMetric.user_id == user_id, DailyMetric.date > today - timedelta(days=MEASURED_WITHIN_DAYS), DailyMetric.date <= today
        )
    ).first()
    performed = round(sum(r.seconds for r in rows if r.day > today - timedelta(days=7 * WEEKS)) / 60 / WEEKS)
    if measured is None or not rows:
        return Signals(missing="no_metrics" if measured is None else "no_workouts", performed_minutes=performed), {}

    average = sum(r.load for r in before) / WEEKS
    snap = readiness.snapshot(session, user_id, today)
    warnings = {f["code"]: f["text"] for f in snap["flags"] if f["code"] in BODY_FLAGS}
    for alert in session.exec(
        select(MetricAlert).where(
            MetricAlert.user_id == user_id, col(MetricAlert.ended_on).is_(None), MetricAlert.started_on <= today,
            MetricAlert.last_seen_on > today - timedelta(days=MEASURED_WITHIN_DAYS),
        )
    ).all():
        if alert.rule in ALERTS:
            code, text = ALERTS[alert.rule]
            warnings.setdefault(code, text)
    verdict = snap["verdict"]
    # "Recovered" has to be measured: no verdict, or one from load alone, is not it.
    recovered = bool(verdict and verdict["level"] in ("push", "normal") and (snap["hrv"] or verdict["source"] == "garmin"))

    this = _week_counts(session, user_id, sunday)
    last_sunday = sunday - timedelta(days=7)
    last = _week_counts(session, user_id, last_sunday) if last_sunday >= program.starts_on else None
    started = sunday >= program.starts_on
    good, bad = _keys(session, user_id, today)
    extra = _repeated_extra(this, last) if last else None
    signals = Signals(
        progress=progress(session, user_id, program.goal, today), key_good=good, key_bad=bad,
        # Four weeks to compare with, or a first week of training would be a jump.
        load_ratio=sum(r.load for r in this_week) / average if average and len({(today - r.day).days // 7 for r in before}) == WEEKS else None,
        recovery_good=recovered and not warnings, body_warnings=tuple(warnings.items()),
        missed=(len(this["missed"]), len(last["missed"])) if started and last else (0, 0),
        extras=(1, 1) if extra else (len(this["extras"]) if started else 0, 0),
        extra_before_bad_key=started and _extra_before_bad_key(this), performed_minutes=performed,
    )
    beside = {
        "missed_names": frozenset(w.name for w in this["missed"]), "extra_count": len(this["extras"]), "missed_count": len(this["missed"]),
        "extra": extra or ({"day": week_index(this["extras"][0].start_time.date())} if this["extras"] else None),
    }
    return signals, beside
