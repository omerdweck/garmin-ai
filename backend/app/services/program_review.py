"""
Saturday's decision, from the measurements to the calendar: decide, write it
down in words, and - only if the athlete says yes - change next week.
"""

from dataclasses import asdict, replace
from datetime import date, timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app.core import clock
from app.models.program_review import ACCEPTED, KEPT, NOTHING, WAITING, ProgramReview
from app.models.training_program import TrainingProgram
from app.models.workout import STATUS_PLANNED, StoredWorkout
from app.models.workout_change import BY_COACH, EDITED, MOVED, VIA_PROGRAM
from app.services import training_program, weekly_adjust, weekly_signals, workout_changes, workout_log, workouts
from app.services.activity_numbers import mm_ss
from app.services.goal_race import prediction_key
from app.services.program_week import minutes_of
from app.services.weekly_adjust import Item
from app.services.weekly_decision import ADVANCE, CONTINUE, EASE, NO_INFO, Decision, Signals, Week, decide
from app.services.workout_schema import parse_workout

# An approved step up, and a proposal that was turned down, are left alone this long.
QUIET_WEEKS = 2

RACE_HE = {"5k": '5 ק"מ', "10k": '10 ק"מ', "half": "חצי מרתון", "marathon": "מרתון"}
MEASURE_HE = {
    "speed_per_beat": "הקצב ביחס לדופק", "power_per_beat": "ההספק ביחס לדופק", "swim_speed": "הקצב בשחייה",
    "best_lift": "השיא המשוער בתרגיל המטרה",
}


# --- deciding ---------------------------------------------------------------------------

def _recent(session: Session, program: TrainingProgram, sunday: date) -> list[ProgramReview]:
    """The reviews of the last two weeks, by the week they were about."""
    return session.exec(
        select(ProgramReview).where(
            ProgramReview.program_id == program.id, ProgramReview.week_start < sunday,
            ProgramReview.week_start > sunday - timedelta(weeks=QUIET_WEEKS),
        )
    ).all()


def _turned_down(recent: list[ProgramReview]) -> frozenset[str]:
    # No answer to an easier week is not a no: with the warning still there it is offered again.
    return frozenset(r.reason for r in recent if r.status == KEPT or (r.status == WAITING and r.decision != EASE))


def _calendar(program: TrainingProgram, sunday: date, rows: list[StoredWorkout]) -> tuple[list[Item], dict[int, int]]:
    """Next week as it is on the calendar, and each row's place in the program's template."""
    regular = training_program.regular_week(program, sunday)
    slots, items = {}, []
    for row in rows:
        if row.status != STATUS_PLANNED:
            continue
        slot = next((
            i for i, r in enumerate(regular)
            if i not in slots.values() and r["spec"]["name"] == row.name and r["spec"]["date"] == row.scheduled_for.isoformat()
        ), None)
        if slot is None:
            continue
        slots[row.id] = slot
        items.append(Item(row.id, (row.scheduled_for - sunday).days, regular[slot]["role"], row.spec))
    return items, slots


def review(session: Session, program: TrainingProgram, week: dict, rows: list[StoredWorkout]) -> Optional[ProgramReview]:
    """
    This Saturday's decision about the week that starts tomorrow, saved once.
    None before the program's first week has passed: there is nothing to look back on.
    """
    sunday = program.starts_on + timedelta(weeks=week["week"] - 1)
    saturday = sunday - timedelta(days=1)  # looked back from here, even if it runs past midnight
    if week["week"] < 2:
        return None
    existing = session.exec(
        select(ProgramReview).where(ProgramReview.program_id == program.id, ProgramReview.week_start == sunday)
    ).first()
    if existing is not None:
        return existing

    signals, beside = weekly_signals.collect(session, program.user_id, program, saturday)
    items, slots = _calendar(program, sunday, rows)
    before = training_program.week_of(program, saturday)
    recent = _recent(session, program, sunday)
    decision = decide(
        signals, Week(minutes_of([i.spec for i in items]), bool(before and week["volume"] < before["volume"])),
        recent_increase=any(r.decision == ADVANCE and r.status == ACCEPTED for r in recent), turned_down=_turned_down(recent),
    )
    adjusted = weekly_adjust.adjust(
        decision, items, signals.performed_minutes, beside.get("missed_count", 0), beside.get("missed_names", frozenset()), beside.get("extra"),
    ) if items else None
    if adjusted is None and decision.kind not in (CONTINUE, NO_INFO):
        decision = replace(decision, kind=CONTINUE, reason=f"nothing_to_change:{decision.reason}")

    def stored(item: Item) -> dict:
        return {**asdict(item), "slot": slots.get(item.id)}

    row = ProgramReview(
        user_id=program.user_id, program_id=program.id, week_start=sunday, decision=decision.kind, reason=decision.reason,
        signals=asdict(signals), before=[stored(i) for i in items], after=[stored(i) for i in adjusted.items] if adjusted else [],
        text=proposal_text(program.goal, signals, decision, adjusted.lines, beside) if adjusted else going_on_text(signals, decision, beside, program.goal),
        lasting=bool(adjusted and adjusted.lasting), status=WAITING if adjusted else NOTHING,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


# --- in words -----------------------------------------------------------------------------

def _facts(goal: dict, signals: Signals) -> list[str]:
    lines = []
    for p in signals.progress:
        if p.name == "race_estimate":
            key = prediction_key(goal.get("distance_m") or 0)
            word = {1: "השתפר", -1: "האט"}.get(p.direction)
            change = f"{word} מ־{mm_ss(p.before)} ל־{mm_ss(p.now)}" if word else f"יציב, {mm_ss(p.now)}"
            target = f" (היעד {mm_ss(goal['target_seconds'])})" if key and goal.get("target_seconds") else ""
            lines.append(f"הזמן המוערך ל־{RACE_HE[key or '10k']} {change}{target}")
        else:
            word = {1: "השתפר", -1: "ירד"}.get(p.direction)
            lines.append(f"{MEASURE_HE[p.name]} {f'{word} ב־{abs(p.change):.0%}' if word else 'יציב'}")
    if signals.key_good + signals.key_bad:
        lines.append(f"{signals.key_good} מתוך {signals.key_good + signals.key_bad} האימונים המרכזיים האחרונים עמדו בתנאים")
    return lines


def _why(decision: Decision, beside: dict) -> str:
    if decision.reason.startswith("body:"):
        return f"הגוף מאותת על עומס: {', '.join(decision.because)}. נראה שעדיף שבוע קל יותר."
    if decision.reason == "level":
        said = {"key_workouts": "רוב האימונים המרכזיים לא עמדו בתנאים", "load_jump": "העומס שבוצע קפץ מול השבועות הקודמים"}
        because = [said[b] for b in decision.because if b in said]
        return f"{'; '.join(because) + '. ' if because else ''}נראה שעדיף להמשיך מהרמה הנוכחית."
    if decision.reason == "fewer":
        return "שבועיים ברצף בוצעו פחות אימונים מהמתוכנן, והמדדים לא ירדו. אולי התוכנית צפופה מדי לשגרה."
    if decision.reason == "include_extra":
        return f"שבועיים ברצף נוסף אימון ({beside['extra']['name']}), והגוף התאושש טוב."
    if decision.reason == "order":
        return "אימון נוסף היה סמוך לאימון המרכזי, ונראה שהביצוע בו נפגע."
    return "ההתאוששות טובה, ונראה שאפשר להתקדם צעד."


TITLES = {"ease": "שבוע קל יותר", "advance": "להתקדם צעד", "adapt": "להתאים את השבוע"}


def proposal_text(goal: dict, signals: Signals, decision: Decision, lines: list[str], beside: dict) -> str:
    facts = _facts(goal, signals)
    parts = [f"💡 *הצעה לשבוע הבא: {TITLES[decision.kind]}*"]
    if facts:
        parts.append("*4 השבועות האחרונים:*\n" + "\n".join(f"   {f}" for f in facts))
    parts.append(_why(decision, beside))
    parts.append("*מה ישתנה:*\n" + "\n".join(f"   {line}" for line in lines) + "\n   כל השאר בלי שינוי.")
    parts.append("_בלי תשובה, השבוע הרגיל נשאר._")
    return "\n\n".join(parts)


def going_on_text(signals: Signals, decision: Decision, beside: dict, goal: dict) -> str:
    if decision.kind == NO_INFO:
        what = "אין מדידות מהשעון מהימים האחרונים" if decision.reason == "no_metrics" else "אין אימונים מהשבועות האחרונים"
        return f"{what}, ולכן אי אפשר לבחון שינוי. ממשיכים לפי התוכנית."
    if decision.reason == "easy_week_ahead":
        return f"הגוף מאותת על עומס ({', '.join(decision.because)}). השבוע הבא קל ממילא, ולכן ממשיכים לפי התוכנית."
    lines = ["ממשיכים לפי התוכנית."]
    if signals.body_warnings:
        lines.append(f"עדיין יש סימני עומס ({', '.join(text for _, text in signals.body_warnings)}). אפשר לכתוב לי בכל רגע ונקל.")
    if beside.get("extra_count"):
        lines.append("מה שנעשה מעבר לתוכנית נספר.")
    if beside.get("missed_count"):
        lines.append("מה שלא בוצע לא עובר לשבוע הבא.")
    if weekly_signals.measurable(goal) and not signals.progress:
        lines.append("עוד אין מספיק אימונים דומים כדי לומר אם הכושר השתנה.")
    return " ".join(lines)


# --- the athlete's answer --------------------------------------------------------------------

def waiting(session: Session, user_id: int) -> Optional[ProgramReview]:
    """The proposal still open: of the active program, for a week that isn't over."""
    return session.exec(
        select(ProgramReview).join(TrainingProgram, col(TrainingProgram.id) == col(ProgramReview.program_id)).where(
            ProgramReview.user_id == user_id, ProgramReview.status == WAITING, TrainingProgram.status == "active",
            ProgramReview.week_start > clock.today() - timedelta(days=7),
        ).order_by(col(ProgramReview.week_start).desc())
    ).first()


def latest(session: Session, program: TrainingProgram) -> Optional[ProgramReview]:
    return session.exec(
        select(ProgramReview).where(ProgramReview.program_id == program.id).order_by(col(ProgramReview.week_start).desc())
    ).first()


def _take(session: Session, user_id: int, review_id: int, status: str) -> Optional[ProgramReview]:
    """The open proposal, now answered. None when it isn't open, or was answered a moment ago elsewhere."""
    found = waiting(session, user_id)
    if found is None or found.id != review_id:
        return None
    row = session.exec(
        select(ProgramReview).where(ProgramReview.id == review_id, ProgramReview.status == WAITING)
        .with_for_update().execution_options(populate_existing=True)
    ).first()
    if row is None:
        session.rollback()
        return None
    row.status, row.answered_at = status, clock.now_utc()
    session.add(row)
    return row


def keep(session: Session, user_id: int, review_id: int) -> bool:
    row = _take(session, user_id, review_id, KEPT)
    if row is None:
        return False
    session.commit()
    return True


def _same_steps(a: dict, b: dict) -> bool:
    return {k: v for k, v in a.items() if k != "date"} == {k: v for k, v in b.items() if k != "date"}


def accept(session: Session, user_id: int, review_id: int) -> Optional[list[str]]:
    """
    Puts the proposal on the calendar. Returns the names of workouts it left
    alone - done, on the watch, or changed by hand since. None when the
    proposal is no longer open.
    """
    review = _take(session, user_id, review_id, ACCEPTED)
    if review is None:
        return None
    program = session.get(TrainingProgram, review.program_id)
    after = {i["id"]: i for i in review.after if i["id"] is not None}
    left = []
    rows = {i["id"]: session.get(StoredWorkout, i["id"]) for i in review.before}
    to_do = {r.id for r in workout_log.still_to_do(session, user_id, [r for r in rows.values() if r is not None])}
    for old in review.before:
        new, row = after.get(old["id"]), rows[old["id"]]
        if new is not None and new["day"] == old["day"] and _same_steps(new["spec"], old["spec"]):
            continue
        day = review.week_start + timedelta(days=old["day"])
        target = review.week_start + timedelta(days=(new or old)["day"])
        untouched = row is not None and row.status == STATUS_PLANNED and row.scheduled_for == day and _same_steps(row.spec, old["spec"])
        if not untouched or row.id not in to_do or min(day, target) < clock.today():
            left.append(old["spec"]["name"])
            continue
        if new is None:
            workouts.remove_from_program(session, row)
            continue
        snapshot = workout_changes.snapshot(row)
        row.scheduled_for = target
        row.spec = {**new["spec"], "date": target.isoformat()}
        workout_changes.record(session, row, EDITED if day == target else MOVED, snapshot, actor=BY_COACH, via=VIA_PROGRAM)
        session.add(row)
    if review.lasting:
        _go_on_from(session, program, review)
    added = [i for i in review.after if i["id"] is None]
    training_program.add_to_week(session, program, review.week_start, added)  # commits everything above with it
    return left


def _go_on_from(session: Session, program: TrainingProgram, review: ProgramReview) -> None:
    """The weeks after start from the accepted one. Without committing."""
    week = training_program.week_of(program, review.week_start)
    regular = training_program.regular_week(program, review.week_start)
    was, now = {i["slot"] for i in review.before}, {i["slot"]: i for i in review.after if i["slot"] is not None}

    def entry(day: int, role: str, spec: dict) -> dict:
        return {"day": day, "role": role, "spec": {k: v for k, v in spec.items() if k != "date"}}

    template = []
    for slot, item in enumerate(regular):
        if slot in now:
            template.append(entry(now[slot]["day"], now[slot]["role"], now[slot]["spec"]))
        elif slot not in was:  # wasn't on the calendar that week, so nothing was said about it
            day = (date.fromisoformat(item["spec"]["date"]) - review.week_start).days
            template.append(entry(day, item["role"], item["spec"]))
    template += [entry(i["day"], i["role"], i["spec"]) for i in review.after if i["id"] is None]
    template = [t for t in template if parse_workout(t["spec"])[0]]
    if not template:
        return
    change = len(template) - len(regular)
    if change:
        program.outline = {**program.outline, "phases": [
            {**p, "workouts_per_week": min(14, max(1, p["workouts_per_week"] + change))} if index >= week["phase_index"] else p
            for index, p in enumerate(program.outline["phases"])
        ]}
    program.template, program.template_volume, program.template_phase = template, week["volume"], week["phase_index"]
    session.add(program)
