"""
Which muscles strength workouts hit, from the sets Garmin recorded.

Garmin offers several candidate exercises per set with a confidence score;
the likeliest known one wins, and a set it couldn't name is counted as
unknown rather than guessed. Shared by the workout page, the 30-day muscle
map and the bot's text.
"""

from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from sqlmodel import Session, select

from app.models.activity import Activity

STRENGTH_TYPE = "strength_training"


def best_category(entry: dict) -> Optional[str]:
    """The exercise category of one set, or None if Garmin couldn't tell."""
    known = [e for e in entry.get("exercises") or [] if e.get("category") not in (None, "UNKNOWN")]
    return max(known, key=lambda e: e.get("probability") or 0)["category"] if known else None


def active_sets(exercise_sets: Optional[dict]) -> list[dict]:
    return [e for e in (exercise_sets or {}).get("exerciseSets") or [] if e.get("setType") == "ACTIVE"]


def pretty(category: str) -> str:
    return category.replace("_", " ").title()


def summarize(all_sets: Iterable[Optional[dict]]) -> dict:
    """Sets and reps per muscle and per exercise, most worked first."""
    from app.services.activity_view import EXERCISE_MUSCLE_GROUPS

    by_muscle: dict[str, dict] = {}
    by_exercise: dict[str, dict] = {}
    total = unknown = 0
    for exercise_sets in all_sets:
        for entry in active_sets(exercise_sets):
            total += 1
            category = best_category(entry)
            if category is None:
                unknown += 1
                continue
            reps = entry.get("repetitionCount") or 0
            muscle = EXERCISE_MUSCLE_GROUPS.get(category)
            row = by_exercise.setdefault(
                category, {"exercise": pretty(category), "muscle": muscle, "sets": 0, "reps": 0}
            )
            row["sets"] += 1
            row["reps"] += reps
            if muscle:
                group = by_muscle.setdefault(muscle, {"muscle": muscle, "sets": 0, "reps": 0})
                group["sets"] += 1
                group["reps"] += reps

    def ranked(rows: dict) -> list[dict]:
        return sorted(rows.values(), key=lambda r: (-r["sets"], -r["reps"]))

    return {"sets": total, "unknown_sets": unknown, "muscles": ranked(by_muscle), "exercises": ranked(by_exercise)}


def window(session: Session, user_id: int, today: date, days: int) -> dict:
    """The last `days` days of strength workouts together."""
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time())
    rows = session.exec(
        select(Activity.exercise_sets).where(
            Activity.user_id == user_id, Activity.activity_type == STRENGTH_TYPE, Activity.start_time >= start
        )
    ).all()
    return {
        "days": days,
        "workouts": len(rows),
        # Sets are fetched per workout, so some may not have theirs yet; the page says so.
        "workouts_with_sets": sum(1 for r in rows if active_sets(r)),
        **summarize(rows),
    }
