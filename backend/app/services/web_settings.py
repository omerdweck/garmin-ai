"""
The website's settings page: when the summaries come, which unprompted coach
messages are on, what the coach remembers, and the account itself.

Runs in the public API process as web_rw, which can read and update only the
preference columns of "user" (migration d7a2c4e6f8b1) - so every query here
names its columns instead of loading the whole row. Actions that touch other
tables (pausing Garmin, deleting notes, deleting the account) are carried out
by the worker: see act().
"""

import logging
from typing import Optional

from sqlalchemy import update
from sqlmodel import Session, select

from app.core import clock
from app.models.garmin_account import GarminAccount
from app.models.user import User
from app.services import gender, push
from app.services.athlete_profile import clear_notes, delete_note, profile_as_dict
from app.services.readiness import DEFAULT_SLEEP_TARGET_MINUTES

PREFERENCES = (
    "daily_summary_hour", "weekly_summary_day", "weekly_summary_hour", "notify_post_workout", "notify_anomalies",
    "sleep_target_minutes", "gender_choice",
)


def read(session: Session, user_id: int) -> dict:
    row = session.exec(
        select(
            User.daily_summary_hour, User.weekly_summary_day, User.weekly_summary_hour,
            User.notify_post_workout, User.notify_anomalies, User.sleep_target_minutes,
            User.gender_garmin, User.gender_choice,
            User.telegram_chat_id, User.email,
        ).where(User.id == user_id)
    ).one()
    account = session.exec(
        select(GarminAccount.linked_at, GarminAccount.disconnected_at, GarminAccount.last_sync_at)
        .where(GarminAccount.user_id == user_id)
    ).first()
    return {
        "daily_summary_hour": row.daily_summary_hour,
        "weekly_summary_day": row.weekly_summary_day,
        "weekly_summary_hour": row.weekly_summary_hour,
        "notify_post_workout": row.notify_post_workout,
        "notify_anomalies": row.notify_anomalies,
        # Never null on the way out: the page shows the target in effect.
        "sleep_target_minutes": row.sleep_target_minutes or DEFAULT_SLEEP_TARGET_MINUTES,
        # What Garmin says ("male", "female" or null) and the member's correction (null = follow Garmin).
        "gender_garmin": gender.effective(row.gender_garmin, None),
        "gender_choice": row.gender_choice,
        "telegram_linked": row.telegram_chat_id is not None,
        "email": row.email,
        "garmin": {
            "linked": account is not None,
            "paused": bool(account and account.disconnected_at),
            "last_sync_at": clock.utc_to_local(account.last_sync_at).isoformat() if account and account.last_sync_at else None,
        },
    }


def save(session: Session, user_id: int, changes: dict) -> dict:
    """Only the keys given change. The weekly day and hour go together: both set, or both off."""
    values = {k: v for k, v in changes.items() if k in PREFERENCES}
    if "weekly_summary_day" in values or "weekly_summary_hour" in values:
        day, hour = values.get("weekly_summary_day"), values.get("weekly_summary_hour")
        if day is None or hour is None:
            values["weekly_summary_day"] = values["weekly_summary_hour"] = None
    if values:
        session.connection().execute(update(User.__table__).where(User.__table__.c.id == user_id).values(**values))
        session.commit()
    return read(session, user_id)


def profile(session: Session, user_id: int) -> dict:
    return profile_as_dict(session, user_id)


# --- carried out by the worker (app.tasks.web_account_task) --------------------------

ACTIONS = ("delete_note", "clear_notes", "pause_garmin", "resume_garmin", "delete_account")


def act(session: Session, user_id: int, action: str, note_id: Optional[int] = None) -> dict:
    """Runs in the worker, with full rights. Every action is scoped to user_id."""
    from telegram import ReplyKeyboardRemove

    from app.services.account_lifecycle import delete_user_completely, disconnect, reconnect

    if action == "delete_note":
        if note_id is None or not delete_note(session, user_id, note_id):
            return {"ok": False, "message": "הזיכרון הזה כבר לא קיים."}
        return {"ok": True, "message": "🗑 נמחק."}
    if action == "clear_notes":
        count = clear_notes(session, user_id)
        return {"ok": True, "message": f"🧹 נמחקו {count} זיכרונות."}
    if action == "pause_garmin":
        disconnect(session, user_id)
        _tell_telegram(session, user_id, "🔌 עצרת את הסנכרון מהאתר. כל הנתונים נשמרו, ואפשר לחזור מ־⚙️ הגדרות.")
        return {"ok": True, "message": "🔌 הסנכרון והסיכומים הופסקו. כל הנתונים נשמרו."}
    if action == "resume_garmin":
        already_current = reconnect(session, user_id)
        if not already_current:
            from app.celery_app import celery_app

            celery_app.send_task("app.tasks.sync_one_user_task", args=[user_id])
        return {"ok": True, "message": "✅ חזרת לפעולה!" + ("" if already_current else " מסנכרן את הנתונים העדכניים…")}
    if action == "delete_account":
        chat_id = delete_user_completely(session, user_id)
        if chat_id is not None:
            # The bot's menu would otherwise keep offering actions for an account that is gone.
            _send(chat_id, "🗑 החשבון נמחק מהאתר, וכל המידע הוסר.\nאם תרצה לחזור - שלח /start.", ReplyKeyboardRemove())
        return {"ok": True, "message": "🗑 הכל נמחק."}
    return {"ok": False, "message": "פעולה לא מוכרת."}


def _send(chat_id: int, text: str, reply_markup=None) -> None:
    from app.core.telegram_client import send_telegram_message

    try:
        send_telegram_message(chat_id, text, markdown=False, reply_markup=reply_markup)
    except Exception:  # Telegram being down must not undo or fail the action itself
        logging.getLogger(__name__).warning("Could not tell chat about a website account action", exc_info=True)


def _tell_telegram(session: Session, user_id: int, text: str) -> None:
    """Not for someone who gets their notifications in the app: they just did this there."""
    if push.has_device(session, user_id):
        return
    chat_id = session.exec(select(User.telegram_chat_id).where(User.id == user_id)).first()
    if chat_id is not None:
        _send(chat_id, text)
