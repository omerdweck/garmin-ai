"""A program in words: what the athlete approves, on Telegram and on the website."""

from app.models.training_program import TrainingProgram
from app.models.plan_session import DAY_NAMES_HE
from app.services.program_week import minutes_of
from app.services.workout_view import SPORT_LABELS

PHASE_HE = {"base": "בסיס", "build": "בנייה", "specific": "אימונים ייעודיים", "taper": "הורדת עומס לפני היעד"}


def _day(iso: str) -> str:
    year, month, day = iso.split("-")
    return f"{day}.{month}.{year}"


def describe(program: TrainingProgram) -> str:
    goal, outline = program.goal, program.outline
    lines = [
        f"🎯 *{goal['title']}*",
        f"עד {_day(goal['target_date'])} · {program.weeks} שבועות, מ־{_day(program.starts_on.isoformat())}",
        "", outline["assessment"], "",
    ]
    week = 1
    for phase in outline["phases"]:
        last = week + len(phase["weekly_volume"]) - 1
        span = f"שבוע {week}" if last == week else f"שבועות {week}–{last}"
        lines.append(f"*{PHASE_HE[phase['name']]}* · {span} · {phase['workouts_per_week']} אימונים בשבוע")
        lines.append(f"   {phase['focus']}")
        week = last + 1
    if outline.get("checkpoints"):
        lines += ["", "*נקודות בדיקה*"]
        lines += [f"   שבוע {c['week']}: {c['test']}" for c in sorted(outline["checkpoints"], key=lambda c: c["week"])]
    lines += ["", f"*השבוע הראשון* · כ־{minutes_of([t['spec'] for t in program.template])} דק'"]
    for item in sorted(program.template, key=lambda t: t["day"]):
        lines.append(f"   {DAY_NAMES_HE[item['day']]}: {SPORT_LABELS.get(item['spec']['sport'], ('🏅', ''))[0]} {item['spec']['name']}")
    lines += ["", "_אישור אחד לכל התוכנית: הסיכום השבועי יגיע בשבת, ואחריו השבוע הבא נכנס ללוח. שליחה לשעון ושינוי בתוכנית יחכו תמיד לאישור שלך._"]
    return "\n".join(lines)


KEPT_TEXT = "👍 השבוע הרגיל נשאר."
CLOSED_TEXT = "ההצעה הזו כבר לא פתוחה. אפשר לכתוב לי מה לשנות."


def accepted_text(left: list[str]) -> str:
    text = "✅ השבוע עודכן בלו״ז."
    if left:
        text += f" לא נגעתי ב: {', '.join(left)}, כי כבר בוצע, נשלח לשעון או שונה ידנית."
    return text
