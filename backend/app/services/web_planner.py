"""
The website's training week, calorie tracking and manual workouts - the same
screens the bot has under 🗓, 🍽 and ➕, on the same tables.

Reading runs in the public API process as web_rw (see migration e1f3a5c7b9d2):
every query names its columns or reads a table the role may read whole.
Changing anything runs in the worker through act(): moving or deleting a
workout can mean a Garmin call with the member's token, which only the worker
can decrypt, and the public process can't write these tables at all.
"""

import base64
import logging
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from sqlmodel import Session, col, func, select

from app.core import clock
from app.core.garmin_client import GarminAuthError, GarminRateLimitError, GarminRequestError
from app.models.activity import SOURCE_MANUAL, Activity
from app.models.calorie_entry import CalorieBurnOverride, CalorieEntry
from app.models.daily_metric import DailyMetric
from app.models.plan_session import DAY_NAMES_HE, week_index
from app.models.user import User
from app.models.workout import STATUS_DRAFT, STATUS_PLANNED, STATUS_SENT, StoredWorkout
from app.services import calorie_tracking as calories
from app.services import goal_race
from app.services import manual_activity as manual
from app.services import workouts as workout_service
from app.services.activity_view import type_label
from app.services.plan_view import day_label, discipline_label
from app.services.schedule import DONE, MISSED, week_schedule
from app.services.workout_files import FORMATS, FileError, available_formats
from app.services.workout_schema import ALLOWED_ENDS, ALLOWED_TARGETS, estimated_seconds, parse_workout
from app.services.workout_stats import dashboard_sport
from app.services.workout_view import SPORT_LABELS, describe

logger = logging.getLogger(__name__)

# The same span the bot's week view offers.
OLDEST_WEEK, NEWEST_WEEK = -4, 2
# Days a workout can be moved to: today and the two weeks after it.
PICKABLE_DAYS = 14
# How far back a workout done without the watch can be entered, as in the bot.
MANUAL_DAYS_BACK = 3


class PlannerError(Exception):
    """A refusal worth showing the member as it is."""


# --- reading ---------------------------------------------------------------------

def _sender(session: Session, user_id: int) -> SimpleNamespace:
    """What can_send_to_watch needs, without loading the whole user row."""
    chat_id = session.exec(select(User.telegram_chat_id).where(User.id == user_id)).one()
    return SimpleNamespace(telegram_chat_id=chat_id)


def pick_days(today: Optional[date] = None) -> list[dict]:
    today = today or clock.today()
    return [
        {"date": d.isoformat(), "label": day_label(d, today)}
        for d in (today + timedelta(days=i) for i in range(PICKABLE_DAYS))
    ]


def _done(a: Activity) -> dict:
    """A finished workout: enough to list it, and for a tap to open it."""
    return {
        "id": a.id,
        "label": type_label(a.activity_type),
        "name": a.activity_name or "",
        "sport": dashboard_sport(a.activity_type),
        "start": a.start_time.isoformat(),
        "seconds": round(a.duration_seconds or 0),
        "minutes": round((a.duration_seconds or 0) / 60) or None,
        "km": round(a.distance_meters / 1000, 1) if a.distance_meters and a.distance_meters > 100 else None,
        "manual": a.source == SOURCE_MANUAL,
    }


def schedule(session: Session, user_id: int, offset: int) -> dict:
    offset = max(OLDEST_WEEK, min(NEWEST_WEEK, offset))
    today = clock.today()
    sender = _sender(session, user_id)
    ftp = workout_service.user_ftp(session, user_id)
    days = []
    for day in week_schedule(session, user_id, offset):
        # A planned workout that was done shows once, as done: the activity
        # that fulfilled it isn't listed again beside it (as in the bot).
        unmatched = list(day.done)
        planned = []
        for workout, state in day.planned:
            match = None
            if state == DONE:
                match = day.fulfilled_by(workout, unmatched)
            emoji = SPORT_LABELS.get(workout.sport, ("🏅", ""))[0]
            planned.append({
                "id": workout.id,
                "name": workout.name,
                "sport": workout.sport,
                "emoji": emoji,
                "state": state,
                # The activity that fulfilled it: what a tap on a done workout opens.
                # Done on another day, it is listed there.
                "activity": _done(match) if match is not None and match.start_time.date() == day.day else None,
                "on_watch": workout.status == STATUS_SENT,
                "can_send": (
                    state not in (DONE, MISSED)
                    and workout.status == STATUS_PLANNED
                    and day.day >= today
                    and workout_service.can_send_to_watch(sender, workout.sport)
                ),
                "files": workout_files(sender, workout, ftp) if state not in (DONE, MISSED) else [],
            })
        days.append({
            "date": day.day.isoformat(),
            "name": DAY_NAMES_HE[week_index(day.day)],
            "short": day.day.strftime("%d.%m"),
            "is_today": day.day == today,
            "is_past": day.day < today,
            "done": [_done(a) for a in unmatched],
            "planned": planned,
            "template": [
                {"label": discipline_label(disc).split(" ", 1)[0], "title": s.title, "rest": s.is_rest}
                for s, disc in day.template
            ],
        })
    return {
        "offset": offset,
        "can_prev": offset > OLDEST_WEEK,
        "can_next": offset < NEWEST_WEEK,
        "days": days,
        "pick_days": pick_days(today),
    }


def _calorie_settings(session: Session, user_id: int):
    return session.exec(
        select(
            User.daily_calorie_target,
            User.calorie_reminder_hour_1,
            User.calorie_reminder_hour_2,
            User.calorie_reminder_hour_3,
        ).where(User.id == user_id)
    ).one()


def _local_time(stamp: datetime) -> str:
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(clock.LOCAL_TZ).strftime("%H:%M")


def calorie_day(session: Session, user_id: int) -> dict:
    row = _calorie_settings(session, user_id)
    reminders = sorted(h for h in (row[1], row[2], row[3]) if h is not None)
    if row.daily_calorie_target is None:
        return {"tracking": False, "reminders": reminders}

    today = clock.today()
    entries = session.exec(
        select(CalorieEntry.id, CalorieEntry.calories, CalorieEntry.created_at)
        .where(CalorieEntry.user_id == user_id, CalorieEntry.entry_date == today)
        .order_by(col(CalorieEntry.created_at))
    ).all()
    consumed = sum(e.calories for e in entries)

    override = session.exec(
        select(CalorieBurnOverride.calories)
        .where(CalorieBurnOverride.user_id == user_id, CalorieBurnOverride.date == today)
    ).first()
    if override is not None:
        burned, source = override, calories.SOURCE_MANUAL
    else:
        burned = session.exec(
            select(DailyMetric.total_calories).where(DailyMetric.user_id == user_id, DailyMetric.date == today)
        ).first()
        source = calories.SOURCE_GARMIN if burned is not None else calories.SOURCE_NONE

    cutoff = today - timedelta(days=calories.AVERAGE_WINDOW_DAYS)
    average = session.exec(
        select(func.avg(DailyMetric.total_calories)).where(
            DailyMetric.user_id == user_id,
            DailyMetric.date >= cutoff,
            col(DailyMetric.total_calories).is_not(None),
        )
    ).one()

    return {
        "tracking": True,
        "target": row.daily_calorie_target,
        "consumed": consumed,
        "entries": [
            {"id": e.id, "calories": e.calories, "at": _local_time(e.created_at)}
            for e in entries
        ],
        "burned": burned,
        "burn_source": source,
        "burn_provisional": calories.is_burn_provisional(today, source),
        "weekly_average": int(round(average)) if average else None,
        "reminders": reminders,
    }


def manual_recent(session: Session, user_id: int) -> dict:
    rows = session.exec(
        select(Activity.id, Activity.activity_type, Activity.start_time, Activity.duration_seconds, Activity.distance_meters)
        .where(Activity.user_id == user_id, Activity.source == SOURCE_MANUAL)
        .order_by(col(Activity.start_time).desc())
        .limit(10)
    ).all()
    today = clock.today()
    return {
        "types": [
            {"key": key, "label": label, "distance": manual.takes_distance(key), "swim": key == "lap_swimming"}
            for key, label in manual.MANUAL_TYPES
        ],
        "efforts": [{"value": value, "label": label} for value, label in manual.EFFORT_LEVELS],
        "default_effort": manual.DEFAULT_EFFORT,
        "days": [
            {"offset": i, "label": ("היום", "אתמול")[i] if i < 2 else f"לפני {i} ימים"}
            for i in range(MANUAL_DAYS_BACK + 1)
        ],
        "recent": [
            {
                "id": r.id,
                "label": manual.type_label(r.activity_type),
                "day": "אתמול" if r.start_time.date() == today - timedelta(days=1) else day_label(r.start_time.date(), today),
                "minutes": round((r.duration_seconds or 0) / 60),
                "distance_m": r.distance_meters,
            }
            for r in rows
        ],
    }


def workout_detail(session: Session, user_id: int, workout_id: int) -> Optional[dict]:
    """One proposed or scheduled workout, with everything its sheet and editor need."""
    row = session.exec(
        select(StoredWorkout).where(
            StoredWorkout.id == workout_id, StoredWorkout.user_id == user_id,
            col(StoredWorkout.status).in_([STATUS_DRAFT, STATUS_PLANNED, STATUS_SENT]),
        )
    ).first()
    workout = parse_workout(row.spec)[0] if row is not None else None
    if workout is None:
        return None
    sender = _sender(session, user_id)
    return {
        "id": row.id,
        "name": row.name,
        "sport": row.sport,
        "status": row.status,
        "day": row.scheduled_for.isoformat() if row.scheduled_for else None,
        "minutes": round(estimated_seconds(workout) / 60),
        "text": describe(workout),
        "spec": workout.model_dump(mode="json", exclude_none=True, exclude={"date"}),
        "targets": sorted(ALLOWED_TARGETS[row.sport]),
        "ends": sorted(ALLOWED_ENDS[row.sport]),
        "pick_days": pick_days(),
        "can_send": workout_service.can_send_to_watch(sender, row.sport),
        "files": workout_files(sender, row, workout_service.user_ftp(session, user_id)),
    }


# --- changing (worker only) ------------------------------------------------------

def _pickable(day_iso: Optional[str]) -> date:
    try:
        day = date.fromisoformat(day_iso or "")
    except ValueError:
        raise PlannerError("צריך לבחור יום.")
    today = clock.today()
    if not today <= day < today + timedelta(days=PICKABLE_DAYS):
        raise PlannerError("אפשר לבחור יום מהיום ועד השבועיים הקרובים.")
    return day


def workout_files(user, row: StoredWorkout, ftp: Optional[int]) -> list[str]:
    """
    The files this workout can be downloaded as, as in the bot: .fit where
    it may go to the watch (Garmin writes it), and the trainer formats
    (.zwo/.erg/.mrc) its steps can be expressed in.
    """
    workout, _ = parse_workout(row.spec)
    if workout is None:
        return []
    files = ["fit"] if workout_service.can_send_to_watch(user, row.sport) else []
    return files + available_formats(workout, ftp)


FILE_TYPES = {"fit": "application/vnd.ant.fit", "zwo": "application/xml", "erg": "text/plain", "mrc": "text/plain"}


def _file(session: Session, user: User, p: dict) -> dict:
    """One workout as a file, base64 in the job result - a few KB at most."""
    fmt = p.get("format")
    if fmt not in FILE_TYPES:
        raise PlannerError("סוג קובץ לא מוכר.")
    try:
        row, workout = workout_service.load_workout(session, user.id, int(p.get("workout_id") or 0))
    except (workout_service.WorkoutNotFound, ValueError, TypeError):
        raise PlannerError("האימון הזה כבר לא קיים.")

    if fmt == "fit":
        try:
            name, content = workout_service.fit_file(session, user, row.id)
        except PermissionError:
            raise PlannerError("קובץ .fit זמין רק לענפים שאפשר לשלוח לשעון.")
        except GarminRateLimitError:
            raise PlannerError("⏳ גרמין מגבילים כרגע את הבקשות. נסה שוב בעוד כמה דקות.")
        except GarminAuthError:
            raise PlannerError("🔌 החיבור לגרמין פג תוקף. אפשר להוריד .fit אחרי שתתחבר מחדש.")
        except (GarminRequestError, workout_service.WorkoutNotFound):
            logger.exception("Garmin could not export workout %s as .fit", row.id)
            raise PlannerError("⚠️ Garmin לא הצליחו להכין את הקובץ. נסה שוב בעוד רגע.")
    else:
        try:
            content = FORMATS[fmt](workout, workout_service.user_ftp(session, user.id)).encode("utf-8")
        except FileError as exc:
            raise PlannerError(str(exc))
        name = workout_service.file_name(row, fmt)

    return {
        "ok": True,
        "message": f"📄 {name}",
        "file": {"name": name, "type": FILE_TYPES[fmt], "data": base64.b64encode(content).decode("ascii")},
    }


def _kept_workout(session: Session, user_id: int, workout_id) -> StoredWorkout:
    """One of the member's workouts that has a day - saved, or on the watch."""
    row = session.get(StoredWorkout, int(workout_id or 0))
    if row is None or row.user_id != user_id or row.status not in (STATUS_PLANNED, STATUS_SENT):
        raise PlannerError("האימון הזה כבר לא בלו״ז - אולי שינית אותו בטלגרם.")
    return row


def _to_watch(session: Session, user: User, row: StoredWorkout, day: date) -> str:
    try:
        sent = workout_service.send_to_watch(session, user, row.id, day, via="web")
    except GarminRateLimitError:
        raise PlannerError("⏳ גרמין מגבילים כרגע את הבקשות. נסה שוב בעוד כמה דקות.")
    except GarminAuthError:
        raise PlannerError("🔌 החיבור לגרמין פג תוקף. אפשר לשלוח אחרי שתתחבר מחדש.")
    except GarminRequestError:
        logger.exception("Garmin rejected workout %s from the website schedule", row.id)
        raise PlannerError("⚠️ Garmin לא קיבלו את האימון. אפשר לבקש מהמאמן גרסה פשוטה יותר.")
    except workout_service.WorkoutNotFound:
        raise PlannerError("האימון הזה לא זמין לשליחה. בדוק שהחיבור לגרמין פעיל.")
    return f"📲 {sent.name} בשעון ל{day_label(day)}. הוא יופיע אחרי הסנכרון הבא."


def _edited(row: StoredWorkout, spec) -> tuple:
    """The member's version, held to the same rules as the coach's, with a refusal in Hebrew."""
    given = spec if isinstance(spec, dict) else {}
    # The sport decides which rules apply, so an edit can't change it.
    workout, errors = parse_workout({**given, "sport": row.sport, "date": None})
    if workout is not None:
        return workout
    logger.info("Edit of workout %s refused: %s", row.id, errors)
    step = re.search(r"step (\d+)", errors[0])
    if step is None:
        step = re.search(r"steps\.(\d+)", errors[0])
        number = int(step.group(1)) + 1 if step else None
    else:
        number = int(step.group(1))
    if "longer than" in errors[0]:
        raise PlannerError("האימון ארוך מדי: עד 6 שעות.")
    if "catalog" in errors[0]:
        raise PlannerError(f"התרגיל בשלב {number} לא קיים ברשימה של Garmin. כדאי לבחור מההצעות.")
    raise PlannerError(f"יש ערך לא תקין בשלב {number}." if number else "לאימון צריך שם ולפחות שלב אחד.")


def _calories_value(value, low: int, high: int, what: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise PlannerError(f"צריך מספר {what}.")
    if not low <= number <= high:
        raise PlannerError(f"{what} צריך להיות בין {low:,} ל-{high:,}.")
    return number


def _require_tracking(session: Session, user_id: int) -> None:
    if _calorie_settings(session, user_id).daily_calorie_target is None:
        raise PlannerError("מעקב הקלוריות כבוי. אפשר להפעיל אותו עם יעד יומי.")


def _act(session: Session, user: User, action: str, p: dict) -> str:
    uid = user.id

    # The training week
    if action == "workout_move":
        row = _kept_workout(session, uid, p.get("workout_id"))
        day = _pickable(p.get("date"))
        if row.status == STATUS_SENT:
            return _to_watch(session, user, row, day)  # moves the Garmin calendar entry too
        workout_service.plan_workout(session, uid, row.id, day, via="web")
        return f"📅 {row.name} עבר ל{day_label(day)}."

    if action == "workout_send":
        row = _kept_workout(session, uid, p.get("workout_id"))
        if p.get("date"):
            day = _pickable(p.get("date"))
            if not workout_service.can_send_to_watch(user, row.sport):
                raise PlannerError("שליחה לשעון לענף הזה עוד לא פתוחה.")
            return _to_watch(session, user, row, day)
        if row.status == STATUS_SENT:
            return f"📲 {row.name} כבר בשעון."
        if not row.scheduled_for or row.scheduled_for < clock.today():
            raise PlannerError("היום של האימון הזה כבר עבר. קודם בחר לו יום חדש.")
        if not workout_service.can_send_to_watch(user, row.sport):
            raise PlannerError("שליחה לשעון לענף הזה עוד לא פתוחה.")
        return _to_watch(session, user, row, row.scheduled_for)

    if action == "workout_edit":
        row = session.get(StoredWorkout, int(p.get("workout_id") or 0))
        if row is None or row.user_id != uid or row.status not in (STATUS_DRAFT, STATUS_PLANNED, STATUS_SENT):
            raise PlannerError("האימון הזה כבר לא קיים.")
        on_watch = row.status == STATUS_SENT
        if on_watch and row.scheduled_for < clock.today():
            raise PlannerError("היום של האימון הזה כבר עבר, ולכן אי אפשר לערוך אותו.")
        workout = _edited(row, p.get("spec"))
        try:
            workout_service.edit_workout(session, user, row.id, workout, via="web")
        except GarminRateLimitError:
            raise PlannerError("גרמין מגבילים כרגע את הבקשות, והאימון נשאר כמו שהיה. אפשר לנסות שוב בעוד כמה דקות.")
        except GarminAuthError:
            raise PlannerError("החיבור לגרמין פג תוקף, והאימון נשאר כמו שהיה. צריך להתחבר מחדש.")
        except (GarminRequestError, workout_service.WorkoutNotFound):
            logger.exception("Garmin rejected the edited workout %s", row.id)
            raise PlannerError("גרמין לא קיבלו את השינוי, והאימון נשאר כמו שהיה.")
        return "האימון עודכן, גם בשעון." if on_watch else "האימון עודכן."

    if action == "workout_delete":
        row = _kept_workout(session, uid, p.get("workout_id"))
        if row.status == STATUS_SENT:
            try:
                workout_service.remove_from_watch(session, user, row.id, via="web")
            except (GarminRateLimitError, GarminAuthError, GarminRequestError, workout_service.WorkoutNotFound):
                logger.exception("Could not remove workout %s from Garmin", row.id)
                raise PlannerError("לא הצלחתי להסיר את האימון מהלוח של Garmin. נסה שוב בעוד כמה דקות.")
            return "🗑 נמחק, גם מהשעון."
        workout_service.discard_draft(session, uid, row.id, via="web")
        return "🗑 נמחק."

    # Calories
    if action == "cal_target":
        if p.get("calories") is None:
            calories.set_target(session, uid, None)
            return "🔕 מעקב הקלוריות כובה. מה שרשמת נשמר."
        target = _calories_value(p.get("calories"), calories.MIN_TARGET, calories.MAX_TARGET, "יעד")
        calories.set_target(session, uid, target)
        return f"🎯 היעד היומי: {target:,} קלוריות."

    if action == "cal_add":
        _require_tracking(session, uid)
        amount = _calories_value(p.get("calories"), calories.MIN_CALORIES, calories.MAX_ENTRY_CALORIES, "קלוריות")
        calories.add_entry(session, uid, amount)
        return f"✅ נוספו {amount:,} קלוריות."

    if action == "cal_delete":
        if not calories.delete_entry(session, uid, int(p.get("entry_id") or 0)):
            raise PlannerError("הרישום הזה כבר לא קיים.")
        return "🗑 הרישום נמחק."

    if action == "cal_burn":
        _require_tracking(session, uid)
        amount = _calories_value(p.get("calories"), calories.MIN_CALORIES, calories.MAX_ENTRY_CALORIES, "שריפה")
        calories.set_burn_override(session, uid, amount)
        return f"🔥 השריפה להיום: {amount:,}."

    if action == "cal_burn_average":
        _require_tracking(session, uid)
        average = calories.weekly_average_burn(session, uid)
        if average is None:
            raise PlannerError("אין לי עדיין ממוצע שריפה מהשעון. אפשר להזין מספר בעצמך.")
        calories.set_burn_override(session, uid, average)
        return f"🔥 השריפה להיום לפי ממוצע השבוע: {average:,}."

    if action == "cal_reminders":
        hours = p.get("hours") or []
        if not isinstance(hours, list) or len(hours) > 3 or any(not isinstance(h, int) or not 0 <= h <= 23 for h in hours):
            raise PlannerError("אפשר לבחור עד 3 שעות תזכורת.")
        _require_tracking(session, uid)
        calories.set_reminder_hours(session, uid, hours)
        return "🔔 התזכורות עודכנו." if hours else "🔕 בלי תזכורות."

    # Workouts done without the watch
    if action == "manual_add":
        kind = p.get("type")
        if kind not in dict(manual.MANUAL_TYPES):
            raise PlannerError("צריך לבחור סוג אימון.")
        offset = p.get("day_offset")
        if not isinstance(offset, int) or not 0 <= offset <= MANUAL_DAYS_BACK:
            raise PlannerError("צריך לבחור יום.")
        minutes = p.get("minutes")
        if not isinstance(minutes, int) or not manual.MIN_DURATION_MINUTES <= minutes <= manual.MAX_DURATION_MINUTES:
            raise PlannerError("משך האימון צריך להיות בין דקה ל-24 שעות.")
        distance = p.get("distance_m")
        if distance is not None:
            limit = manual.MAX_SWIM_DISTANCE_M if kind == "lap_swimming" else manual.MAX_DISTANCE_KM * 1000
            if not manual.takes_distance(kind) or not isinstance(distance, (int, float)) or not 0 < distance <= limit:
                raise PlannerError("המרחק לא נראה נכון.")
        effort = p.get("effort", manual.DEFAULT_EFFORT)
        if effort not in dict(manual.EFFORT_LEVELS):
            raise PlannerError("צריך לבחור כמה קשה היה.")
        manual.create_manual_activity(
            session, uid, kind, manual.build_start_time(offset), minutes, float(distance) if distance else None,
            perceived_effort=effort,
        )
        return "✅ האימון נוסף לרשימה, ונספר בכושר ובעייפות לפי משך × מאמץ."

    if action == "manual_delete":
        if not manual.delete_manual_activity(session, uid, int(p.get("activity_id") or 0)):
            raise PlannerError("האימון הזה כבר לא קיים.")
        return "🗑 האימון נמחק."

    # The goal race
    if action == "race_save":
        try:
            goal_race.save(
                session, uid, clock.today(), name=p.get("name"), day=p.get("date"),
                distance_m=p.get("distance_m"), target_seconds=p.get("target_seconds"),
            )
        except goal_race.GoalRaceError as exc:
            raise PlannerError(str(exc))
        return "התחרות נשמרה."

    if action == "race_delete":
        if not goal_race.delete(session, uid):
            raise PlannerError("אין תחרות שמורה.")
        return "התחרות נמחקה."

    raise PlannerError("פעולה לא מוכרת.")


def act(session: Session, user_id: int, action: str, params: dict) -> dict:
    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return {"ok": False, "message": "החשבון לא פעיל."}
    try:
        if action == "workout_file":
            return _file(session, user, params or {})
        return {"ok": True, "message": _act(session, user, action, params or {})}
    except PlannerError as exc:
        session.rollback()
        return {"ok": False, "message": str(exc)}
