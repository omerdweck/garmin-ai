"""Saturday: next week goes on the calendar, right after the weekly summary."""

from datetime import timedelta
from typing import Optional

from sqlmodel import Session

from app.core import clock
from app.models.plan_session import DAY_NAMES_HE, week_index
from app.models.training_program import TrainingProgram
from app.models.user import User
from app.models.workout import StoredWorkout
from app.services import program_phase, training_program, workout_log
from app.services.program_view import PHASE_HE

SATURDAY = 6
DEFAULT_HOUR = 20
FINISHED = "🏁 *התוכנית הסתיימה.* כל הכבוד על הדרך. אפשר לכתוב לי מה היעד הבא."


def program_of(session: Session, user: User) -> Optional[TrainingProgram]:
    """The program this athlete's Saturday is about, if they have one and it is open to them."""
    return training_program.active(session, user.id) if workout_log.checks_open(user.telegram_chat_id) else None


def prepare_week(session: Session, user: User, program: TrainingProgram) -> tuple[Optional[dict], list[StoredWorkout]]:
    """Next week's line in the outline and its workouts, on the calendar. (None, []) when the program is over."""
    sunday = clock.today() + timedelta(days=7 - week_index(clock.today()))
    week = training_program.week_of(program, sunday)
    if week is None:
        if training_program.week_number(program, sunday) > program.weeks:
            training_program.end(session, user.id)
        return None, []
    if week["phase_index"] != program.template_phase and not training_program.saved_week(session, program, sunday):
        if not program_phase.write_week(session, user, program, week):
            program.template_phase = week["phase_index"]  # not asked again every Saturday
            session.add(program)
            session.commit()
    return week, training_program.save_week(session, program, sunday)


def week_text(week: dict, rows: list[StoredWorkout]) -> str:
    lines = [f"*השבוע הבא מוכן* · שבוע {week['week']} מתוך {week['of']}, {PHASE_HE[week['phase']]}"]
    lines += [f"   {DAY_NAMES_HE[week_index(r.scheduled_for)]}: {r.name}" for r in rows if r.status != "removed"]
    return "\n".join(lines)


