"""
Months of training in a few lines per period, for the coach's
get_training_history: what was done, how the body was, where fitness ended.

Averages are over measured days only, and are left out when too few days were
measured to mean anything. `days_measured` and `partial` say how much of the
period is behind the numbers, so a thin month is never read as a weak one.
"""

from datetime import date, timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app.models.daily_metric import DailyMetric
from app.services.workout_stats import FITNESS_DAYS, Row, _daily_load, _rows, fitness_fatigue, period_for

MAX_PERIODS = {"month": 13, "week": 26}
DEFAULT_PERIODS = {"month": 6, "week": 8}
MIN_MEASURED_DAYS = {"month": 5, "week": 3}

BODY = {
    "sleep_minutes": "sleep_duration_minutes", "sleep_score": "sleep_score", "resting_heart_rate": "resting_heart_rate",
    "hrv": "avg_hrv", "stress": "avg_stress_level", "steps": "steps",
}
RACES = {
    "5k_seconds": "race_predict_5k_seconds", "10k_seconds": "race_predict_10k_seconds",
    "half_seconds": "race_predict_half_seconds", "marathon_seconds": "race_predict_marathon_seconds",
}


def _by_sport(rows: list[Row], weeks: float) -> dict:
    found = {}
    for sport in sorted({r.sport for r in rows}):
        mine = [r for r in rows if r.sport == sport]
        km = sum(r.distance_m for r in mine) / 1000
        entry = {"workouts": len(mine), "hours": round(sum(r.seconds for r in mine) / 3600, 1)}
        if km:
            entry |= {"km": round(km, 1), "km_per_week": round(km / weeks, 1),
                      "longest_km": round(max(r.distance_m for r in mine) / 1000, 1)}
        if sport == "running" and km:
            timed = [r for r in mine if r.distance_m]
            entry["pace_seconds_per_km"] = round(sum(r.seconds for r in timed) / km)
        found[sport] = entry
    return found


def _last(days: list[DailyMetric], column: str) -> Optional[float]:
    return next((getattr(d, column) for d in reversed(days) if getattr(d, column) is not None), None)


def history(session: Session, user_id: int, by: str, periods: Optional[int], today: date) -> dict:
    by = by if by in MAX_PERIODS else "month"
    count = max(1, min(int(periods or DEFAULT_PERIODS[by]), MAX_PERIODS[by]))
    first_day = period_for(by, count - 1, today)[0]
    rows = _rows(session, user_id, first_day, today)
    metrics = session.exec(
        select(DailyMetric).where(
            DailyMetric.user_id == user_id, DailyMetric.date >= first_day, DailyMetric.date <= today
        ).order_by(col(DailyMetric.date))
    ).all()
    begun, load = _daily_load(session, user_id, today)
    fitness = {}
    if begun is not None and begun <= today:
        days = [begun + timedelta(days=i) for i in range((today - begun).days + 1)]
        fitness = dict(zip(days, (f for f, _, _ in fitness_fatigue([load.get(d, 0.0) for d in days]))))

    found = []
    for offset in range(count - 1, -1, -1):
        start, end = period_for(by, offset, today)
        stop = min(end, today)
        mine = [r for r in rows if start <= r.day <= stop]
        days = [m for m in metrics if start <= m.date <= stop]
        if not mine and not days:
            continue
        length = (stop - start).days + 1
        entry = {
            "from": start.isoformat(), "to": stop.isoformat(), "partial": stop < end or (begun or stop) > start,
            "days_measured": f"{len(days)} of {length}",
            "training": _by_sport(mine, length / 7),
        }
        body = {}
        for name, column in BODY.items():
            values = [getattr(d, column) for d in days if getattr(d, column) is not None]
            if len(values) >= MIN_MEASURED_DAYS[by]:
                body[name] = round(sum(values) / len(values))
        if body:
            entry["body_average"] = body
        # A 42-day average has nothing to say before its first 42 days.
        if begun and stop in fitness and (stop - begun).days >= FITNESS_DAYS:
            entry["fitness_at_end"] = round(fitness[stop], 1)
        if (vo2 := _last(days, "vo2_max")) is not None:
            entry["vo2_max_last"] = vo2
        races = {name: value for name, column in RACES.items() if (value := _last(days, column)) is not None}
        if races:
            entry["garmin_race_estimates_last"] = races
        found.append(entry)
    return {"by": by, "periods": found}
