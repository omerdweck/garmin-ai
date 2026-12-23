"""The goal race: saving it (worker) and the countdown the goals tab draws."""

from datetime import date, datetime, timezone
from typing import Optional

from sqlmodel import Session, select

from app.models.goal_race import GoalRace

MIN_DISTANCE_M, MAX_DISTANCE_M = 400, 400_000
MAX_TARGET_SECONDS = 60 * 60 * 60
MAX_DAYS_AHEAD = 2 * 366
# Garmin predicts these four only; a race within 2% of one is that race.
PREDICTED = {"5k": 5_000, "10k": 10_000, "half": 21_097, "marathon": 42_195}


class GoalRaceError(ValueError):
    """A refusal in words for the member."""


def get(session: Session, user_id: int) -> Optional[GoalRace]:
    return session.exec(select(GoalRace).where(GoalRace.user_id == user_id)).first()


def save(session: Session, user_id: int, today: date, *, name, day, distance_m, target_seconds=None) -> GoalRace:
    name = " ".join(str(name or "").split())[:80]
    if not name:
        raise GoalRaceError("צריך לתת לתחרות שם.")
    try:
        when = date.fromisoformat(str(day))
    except ValueError:
        raise GoalRaceError("התאריך לא נראה נכון.")
    if not 0 <= (when - today).days <= MAX_DAYS_AHEAD:
        raise GoalRaceError("התאריך צריך להיות מהיום ועד שנתיים קדימה.")
    if not isinstance(distance_m, (int, float)) or not MIN_DISTANCE_M <= distance_m <= MAX_DISTANCE_M:
        raise GoalRaceError("המרחק לא נראה נכון.")
    if target_seconds is not None and (
        not isinstance(target_seconds, int) or not 60 <= target_seconds <= MAX_TARGET_SECONDS
    ):
        raise GoalRaceError("זמן היעד לא נראה נכון.")
    race = get(session, user_id) or GoalRace(user_id=user_id, name=name, race_date=when, distance_m=0)
    race.name, race.race_date = name, when
    race.distance_m, race.target_seconds = round(distance_m), target_seconds
    race.updated_at = datetime.now(timezone.utc)
    session.add(race)
    session.commit()
    return race


def delete(session: Session, user_id: int) -> bool:
    race = get(session, user_id)
    if race is None:
        return False
    session.delete(race)
    session.commit()
    return True


def prediction_key(distance_m: int) -> Optional[str]:
    return next((k for k, m in PREDICTED.items() if abs(distance_m - m) <= 0.02 * m), None)


def view(race: Optional[GoalRace], today: date, predictions: dict[str, float]) -> Optional[dict]:
    """`predictions`: Garmin's latest finish times in seconds, by race key."""
    if race is None:
        return None
    predicted = predictions.get(prediction_key(race.distance_m) or "")
    return {
        "name": race.name,
        "date": race.race_date.isoformat(),
        "days_left": (race.race_date - today).days,
        "distance_m": race.distance_m,
        "target_seconds": race.target_seconds,
        # None when Garmin predicts no such distance: nothing is estimated here.
        "predicted_seconds": predicted,
        # Positive: the prediction is still slower than the target.
        "gap_seconds": round(predicted - race.target_seconds) if predicted and race.target_seconds else None,
    }
