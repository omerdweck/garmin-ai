"""
What the watch shows: one small answer that fills its home screen, its glance
line and the morning alert.

Everything here is arithmetic and templates - no Claude call. The alert has
to be on the wrist seconds after the data is in, and the reasons are already
sentences written by readiness.py; a model would add cost and a wait.

The alert's rule is the member's own: silent on an ordinary morning. Unlike
the anomaly rules, which look for a pattern over days, one bad night is
enough here, because the question is what to do *today*.
"""

import re
import unicodedata
from typing import Optional

from sqlmodel import Session, select

from app.core import clock
from app.core.config import settings
from app.models.daily_metric import DailyMetric
from app.services import readiness, watch_ease, web_planner
from app.services.schedule import DONE, MISSED, week_schedule
from app.services.workout_schema import estimated_seconds, parse_workout

MAX_REASONS = 3

# Exactly the glyphs in the watch app's font (watch/tools/make_fonts.py):
# anything else would be drawn as a box.
_NOT_FOR_WATCH = re.compile(r"[^\u0020-\u007e\u05d0-\u05ea\u05f3\u05f4°·×–…•\n]")
_SAME_AS = str.maketrans({"־": "-", "—": "–", "‘": "'", "’": "'", "“": '"', "”": '"', "\u00a0": " ", "₪": 'ש"ח', "→": "–"})
_MARKDOWN = re.compile(r"[*_`#]+|^[ \t]*[-•][ \t]+", re.MULTILINE)
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def plain(text: str, limit: int = 700) -> str:
    """Text a watch can draw: no Markdown, no emoji, no invisible direction marks."""
    text = _LINK.sub(r"\1", text or "")
    text = _MARKDOWN.sub("", text).translate(_SAME_AS)
    # An accented letter keeps its base ("fēnix" -> "fenix").
    text = unicodedata.normalize("NFD", text)
    text = _NOT_FOR_WATCH.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", re.sub(r"\n{3,}", "\n\n", text)).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def _hours(minutes: float) -> str:
    h, m = divmod(int(round(minutes)), 60)
    return f"{h}:{m:02d}"


def morning_alert(
    *, snap: dict, sleep_score: Optional[int], workout: Optional[dict], min_minutes: int, min_score: int
) -> Optional[dict]:
    """Pure: today's snapshot in, an alert or None out."""
    sleep = snap.get("sleep") or {}
    minutes = sleep.get("last_night_minutes")
    verdict = snap.get("verdict") or {}
    codes = {f["code"] for f in snap.get("flags", [])}
    short = minutes is not None and (minutes < min_minutes or "short_night" in codes)
    low_score = sleep_score is not None and sleep_score < min_score
    if not (short or low_score or verdict.get("level") in ("easy", "rest")):
        return None

    if short:
        title = f"לילה קצר, {_hours(minutes)} שעות"
    elif low_score:
        title = f"שינה פחות טובה, ציון {sleep_score}"
    else:
        title = verdict["title"]

    if workout and workout["can_ease"]:
        text = f"מתוכנן היום: {workout['name']}. עדיף אימון קל יותר."
    elif workout:
        text = f"מתוכנן היום: {workout['name']}. כדאי להוריד עצימות."
    elif verdict.get("level") in ("easy", "rest"):
        text = verdict["advice"] + "."
    else:
        text = "כדאי לקחת את היום בקלות."

    why = [f["text"] for f in snap.get("flags", [])]
    if low_score:
        why.insert(0, f"ציון השינה היה {sleep_score}")
    return {
        "id": snap["date"],
        "title": plain(title),
        "text": plain(text),
        "why": [plain(w) for w in why[:MAX_REASONS]],
        "ease": bool(workout and workout["can_ease"]),
    }


def _workout_today(session: Session, user_id: int) -> Optional[dict]:
    """The first of today's workouts that is still ahead."""
    today = clock.today()
    plan = next((d for d in week_schedule(session, user_id) if d.day == today), None)
    row = next((w for w, state in (plan.planned if plan else []) if state not in (DONE, MISSED)), None)
    workout = parse_workout(row.spec)[0] if row is not None else None
    if workout is None:
        return None
    return {
        "id": row.id,
        "name": plain(row.name, 40),
        "min": round(estimated_seconds(workout) / 60),
        "can_ease": watch_ease.can_ease(workout),
    }


def calories(session: Session, user_id: int) -> dict:
    day = web_planner.calorie_day(session, user_id)
    if not day["tracking"]:
        return {"on": False}
    last = day["entries"][-1] if day["entries"] else None
    return {
        "on": True,
        "eaten": day["consumed"],
        "target": day["target"],
        "last": {"id": last["id"], "kcal": last["calories"]} if last else None,
        "hours": day["reminders"],
    }


def home(session: Session, user_id: int) -> dict:
    today = clock.today()
    snap = readiness.snapshot(session, user_id, today)
    score = session.exec(
        select(DailyMetric.sleep_score).where(DailyMetric.user_id == user_id, DailyMetric.date == today)
    ).first()
    workout = _workout_today(session, user_id)
    alert = morning_alert(
        snap=snap, sleep_score=score, workout=workout,
        min_minutes=settings.anomaly_sleep_min_minutes, min_score=settings.anomaly_sleep_min_score,
    )
    sleep = snap.get("sleep") or {}
    minutes = sleep.get("last_night_minutes")
    verdict = snap.get("verdict")
    return {
        "date": today.isoformat(),
        "night": minutes is not None or score is not None,
        "sleep": {"min": minutes, "score": score} if minutes is not None or score is not None else None,
        "verdict": (
            {"level": verdict["level"], "title": plain(verdict["title"]), "advice": plain(verdict["advice"])}
            if verdict else None
        ),
        "workout": workout,
        "alert": alert,
        "cal": calories(session, user_id),
        "voice": settings.is_transcription_configured,
        # One sentence for the glance.
        "line": alert["title"] if alert else plain(verdict["title"]) if verdict else "אין עדיין נתונים להיום",
    }
