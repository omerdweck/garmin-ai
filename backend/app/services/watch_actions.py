"""
The changes a watch can make. Runs in the worker, which may write.

Every action is safe to repeat: a watch that lost the answer sends the same
request again, and the second one must not eat a second lunch.
"""

import logging
from datetime import date, timedelta

from sqlmodel import Session

from app.core import clock
from app.core.garmin_client import GarminAuthError, GarminRateLimitError, GarminRequestError
from app.models.user import User
from app.services import calorie_tracking, watch_ease, workouts
from app.services.workout_schema import estimated_seconds

logger = logging.getLogger(__name__)

# A meal logged without a phone nearby waits on the watch; older than this it is a mistake.
MAX_DAYS_LATE = 7


def _no(text: str) -> dict:
    return {"ok": False, "text": text}


def _food(session: Session, user: User, p: dict) -> dict:
    if not calorie_tracking.is_tracking(user):
        return _no("מעקב הקלוריות כבוי. אפשר להפעיל אותו באתר.")
    today = clock.today()
    day = date.fromisoformat(p["date"]) if p.get("date") else today
    # Tomorrow is possible for a moment: the watch's clock and ours differ around midnight.
    if not today - timedelta(days=MAX_DAYS_LATE) <= day <= today + timedelta(days=1):
        return _no("התאריך של הרישום לא תקין.")
    entry = calorie_tracking.add_entry(session, user.id, p["kcal"], on_date=min(day, today), client_id=p["id"])
    return {"ok": True, "entry": entry.id, "text": f"נרשמו {entry.calories:,}"}


def _undo(session: Session, user: User, p: dict) -> dict:
    # Already gone is the state that was asked for.
    calorie_tracking.delete_entry(session, user.id, p["entry"])
    return {"ok": True, "text": "הרישום נמחק"}


def _ease(session: Session, user: User, p: dict) -> dict:
    try:
        row, workout = workouts.load_workout(session, user.id, p["workout"])
    except workouts.WorkoutNotFound:
        return _no("האימון הזה כבר לא קיים.")
    if row.scheduled_for != clock.today():
        return _no("אפשר להקל רק על האימון של היום.")
    if workout.name.startswith(watch_ease.EASY_PREFIX):
        return {"ok": True, "text": "האימון כבר קל"}
    if not watch_ease.can_ease(workout):
        return _no("את האימון הזה אי אפשר להקל מהשעון. אפשר לבקש מהמאמן.")
    easy = watch_ease.easier(workout)
    was_on_watch = row.garmin_workout_id is not None
    try:
        workouts.edit_workout(session, user, row.id, easy)
    except GarminRateLimitError:
        return _no("Garmin עמוסים כרגע. האימון לא השתנה, נסה שוב בעוד כמה דקות.")
    except GarminAuthError:
        return _no("החיבור ל-Garmin פג תוקף. האימון לא השתנה.")
    except (GarminRequestError, workouts.WorkoutNotFound):
        logger.exception("Garmin rejected the easier version of workout %s", row.id)
        return _no("Garmin לא קיבלו את השינוי. האימון לא השתנה.")
    text = f"עודכן ל-{round(estimated_seconds(easy) / 60)} דקות קלות."
    return {"ok": True, "text": text + (" יופיע בשעון אחרי הסנכרון." if was_on_watch else "")}


ACTIONS = {"food": _food, "undo": _undo, "ease": _ease}


def act(session: Session, user_id: int, action: str, params: dict) -> dict:
    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return _no("החשבון לא פעיל.")
    return ACTIONS[action](session, user, params)
