"""How a workout went against its plan, in Hebrew. Templates only: the numbers are exact, so nothing here needs AI."""

from datetime import date
from typing import Optional

from app.models.activity import Activity
from app.models.workout import StoredWorkout
from app.models.workout_result import WorkoutResult
from app.services import workout_check as rules
from app.services.plan_view import day_label
from app.services.workout_match import OTHER_DAY
from app.services.workout_view import SPORT_LABELS, clock

VERDICTS = {
    rules.MET: "✅ עמד בתנאים",
    rules.MORE: "➕ יותר מהמתוכנן",
    rules.PARTIAL: "🟡 עמד חלקית",
    rules.NOT_MET: "🔸 לא עמד בתנאים",
    rules.UNKNOWN: "❔ אי אפשר לדעת",
}
TARGET_NAMES = {"pace": "קצב", "heart_rate": "דופק", "power": "הספק", "cadence": "קדנס"}
# (more than the range, less than the range); pace turns around: fewer seconds is faster.
DIRECTIONS = {
    "pace": ("מהר מהטווח", "לאט מהטווח"), "heart_rate": ("מעל הטווח", "מתחת לטווח"),
    "power": ("מעל הטווח", "מתחת לטווח"), "cadence": ("מעל הטווח", "מתחת לטווח"),
}


def _plain(text: str) -> str:
    """A workout's name inside bold text: a stray * or _ would break the message."""
    return "".join(c for c in text if c not in "*_`[]")


def _amount(what: str, value: float, sport: str) -> str:
    if what == "distance":
        return f"{value:.0f} מ'" if sport == "swimming" or value < 1000 else f"{round(value / 1000, 2):g} ק\"מ"
    if what == "duration":
        return f"{round(value / 60)} דק'"
    if what == "weight":
        return f"{value:g} ק\"ג"
    return f"{value:g} " + {"sets": "סטים", "repetitions": "חזרות", "reps": "חזרות בסט"}[what]


def _value(what: str, value: float, sport: str) -> str:
    if what == "pace":
        return clock(value / 10) if sport == "swimming" else clock(value)
    return f"{value:.0f}"


def _amount_line(check: dict, sport: str) -> Optional[str]:
    if check["actual"] is None or (check["status"] == rules.UNKNOWN):
        return None
    planned, actual = (_amount(check["what"], check[k], sport) for k in ("planned", "actual"))
    exercise = f"{check['exercise']}: " if check.get("exercise") else ""
    about = "כ-" if check.get("rough") else ""
    return f"{exercise}תוכננו {about}{planned}, בוצעו {actual}"


def _target_line(check: dict, sport: str) -> str:
    what, name = check["what"], TARGET_NAMES[check["what"]]
    if check["status"] == rules.UNKNOWN:
        return f"{name}: לא נמדד, אז אי אפשר לדעת"
    harder, easier = DIRECTIONS[what]
    line = f"{name}: "
    if check.get("low") is not None:
        unit = " ל-100 מ'" if what == "pace" and sport == "swimming" else ""
        high = _value(what, check["high"], sport) if check["high"] is not None else None
        low = _value(what, check["low"], sport)
        line += f"היעד {low}-{high}{unit}" if high else f"היעד מ-{low}"
        line += ", "
    if check["of"] == 1:
        if "actual" in check:
            line += f"בפועל {_value(what, check['actual'], sport)}, "
        return line + ("בטווח" if check["met"] else harder if check["harder"] else easier)
    line += f"{check['met']} מתוך {check['of']} בטווח"
    off = [f"{n} {text}" for n, text in ((check["harder"], harder), (check["easier"], easier)) if n]
    return line + (f" ({', '.join(off)})" if off else "")


NOTES = {
    "laps_do_not_fit": "ההקפות בשעון לא תאמו לשלבים של האימון, אז השוויתי רק את הסך הכל.",
    "manual": "האימון הוזן ידנית, אז השוויתי רק משך ומרחק.",
}


def format_result(result: Optional[WorkoutResult], activity: Activity, *, has_plan: bool) -> Optional[str]:
    if result is None:
        return None
    if not result.planned:
        # Worth a line only to someone who is following a plan.
        return "➕ *אימון נוסף*, מחוץ לתוכנית. הוא נספר בעומס שלך כמו כל אימון." if has_plan else None

    checks, sport = result.checks or {}, result.planned["spec"]["sport"]
    lines = [f"*{_plain(result.planned['name'])}: {VERDICTS[result.verdict]}*"]
    if result.method == OTHER_DAY:
        lines.append(f"תוכנן ל{day_label(date.fromisoformat(result.planned['date']))}")
    for check in checks.get("checks", []):
        line = _amount_line(check, sport) if "planned" in check else _target_line(check, sport)
        if line:
            lines.append(line)
    lines += [NOTES[n] for n in checks.get("notes", []) if n in NOTES]
    return "\n".join(lines)


def format_next(row: StoredWorkout) -> str:
    emoji = SPORT_LABELS.get(row.sport, ("🏅", ""))[0]
    return f"⏭ *האימון הבא:* {day_label(row.scheduled_for)}, {emoji} {_plain(row.name)}"
