"""
Which planned workout a performed one fulfilled. Pure functions: how the
candidates are found is workout_log's business.

In order: Garmin's own id (the watch says which workout it was running),
the same sport on the same day, then the same sport up to two days away in
the same week when the amount is about the same. Anything else is an extra
workout - which counts just as much, it only has no plan to be compared to.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from app.models.plan_session import week_index
from app.services.achievements import sport_family

GARMIN_ID, SAME_DAY, OTHER_DAY, EXTRA, CORRECTED = "garmin_id", "same_day", "other_day", "extra", "corrected"

MAX_DAYS_APART = 2
# On another day only a workout of about the same size is taken for the plan.
SIMILAR_AMOUNT = 0.2

# Garmin activity types for sports sport_family() does not group.
OTHER_FAMILIES = {
    "walking": {"walking", "casual_walking", "speed_walking"},
    "hiking": {"hiking"},
    "yoga": {"yoga"},
    "hiit": {"hiit"},
    "mobility": {"mobility", "stretching"},
    "cardio": {"indoor_cardio", "elliptical", "stair_climbing", "indoor_rowing", "rowing"},
}


def activity_family(activity_type: Optional[str]) -> Optional[str]:
    family = sport_family(activity_type)
    if family:
        return family
    for name, types in OTHER_FAMILIES.items():
        if activity_type in types:
            return name
    return activity_type


@dataclass(frozen=True)
class Performed:
    sport: Optional[str]
    day: date
    meters: Optional[float] = None
    seconds: Optional[float] = None
    garmin_workout_id: Optional[int] = None


@dataclass(frozen=True)
class Candidate:
    workout_id: int
    sport: str
    day: Optional[date]
    meters: Optional[float] = None
    seconds: Optional[float] = None
    garmin_ids: frozenset = field(default_factory=frozenset)


# Smaller is better: (rule, days apart, difference in amount).
Score = tuple[int, int, float]
_RULES = (GARMIN_ID, SAME_DAY, OTHER_DAY)


def _difference(done: Performed, plan: Candidate) -> Optional[float]:
    """0 for the same amount, 1 for nothing alike. None when there is nothing to compare."""
    for a, b in ((done.meters, plan.meters), (done.seconds, plan.seconds)):
        if a and b:
            return abs(a - b) / max(a, b)
    return None


def _week(day: date) -> date:
    return day - timedelta(days=week_index(day))


def score(done: Performed, plan: Candidate) -> Optional[Score]:
    """How well this plan explains this workout, or None if it doesn't."""
    difference = _difference(done, plan)
    # Unknown sizes rank behind known ones on the same day.
    amount = 1.0 if difference is None else difference
    if done.garmin_workout_id is not None and done.garmin_workout_id in plan.garmin_ids:
        # A workout can be run again from the watch weeks later: the plan
        # belongs to the time closest to its day.
        return (0, abs((done.day - plan.day).days) if plan.day else 0, amount)
    if plan.day is None or done.sport != plan.sport:
        return None
    apart = abs((done.day - plan.day).days)
    if apart == 0:
        return (1, 0, amount)
    if (
        apart <= MAX_DAYS_APART and _week(done.day) == _week(plan.day)
        and difference is not None and difference <= SIMILAR_AMOUNT
    ):
        return (2, apart, amount)
    return None


def best(done: Performed, candidates: list[Candidate]) -> tuple[Optional[Candidate], str]:
    scored = [(s, c.workout_id, c) for c in candidates if (s := score(done, c)) is not None]
    if not scored:
        return None, EXTRA
    top, _, plan = min(scored, key=lambda item: item[:2])
    return plan, _RULES[top[0]]
