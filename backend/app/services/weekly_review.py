"""Saturday: next week goes on the calendar, right after the weekly summary."""

import logging
from datetime import date, timedelta
from typing import Optional

from sqlmodel import Session
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.core import clock
from app.models.plan_session import DAY_NAMES_HE, week_index
from app.models.program_review import ProgramReview
from app.models.training_program import TrainingProgram
from app.models.user import User
from app.models.workout import StoredWorkout
from app.services import program_phase, program_review, training_program, workout_log
from app.services.program_view import PHASE_HE

logger = logging.getLogger(__name__)

SATURDAY = 6
DEFAULT_HOUR = 20
FINISHED = "🏁 *התוכנית הסתיימה.* כל הכבוד על הדרך. אפשר לכתוב לי מה היעד הבא."


def program_of(session: Session, user: User) -> Optional[TrainingProgram]:
    """The program this athlete's Saturday is about, if they have one and it is open to them."""
    return training_program.active(session, user.id) if workout_log.checks_open(user.telegram_chat_id) else None


def coming_sunday() -> date:
    """The week being prepared. Sunday itself counts: a review that ran past midnight is still about this week."""
    today = clock.today()
    return today + timedelta(days=(7 - week_index(today)) % 7)


def was_missed(session: Session, program: TrainingProgram) -> bool:
    """On Sunday: Saturday's run never happened (the server was down), so the week that started is empty."""
    sunday = coming_sunday()
    return training_program.week_of(program, sunday) is not None and not training_program.saved_week(session, program, sunday)


def prepare_week(session: Session, user: User, program: TrainingProgram) -> tuple[Optional[dict], list[StoredWorkout]]:
    """Next week's line in the outline and its workouts, on the calendar. (None, []) when the program is over."""
    sunday = coming_sunday()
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


def review_keyboard(review: ProgramReview) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ מאשר", callback_data=f"rev:ok:{review.id}"),
         InlineKeyboardButton("להשאיר כמו שהיה", callback_data=f"rev:no:{review.id}")],
        [InlineKeyboardButton("💬 לדבר על זה", callback_data="talk:start")],
    ])


def review_week(session: Session, program: TrainingProgram, week: dict, rows: list[StoredWorkout]) -> Optional[ProgramReview]:
    """Next week is already on the calendar, so whatever goes wrong here costs only the proposal."""
    try:
        return program_review.review(session, program, week, rows)
    except Exception:
        session.rollback()
        logger.exception("No weekly review for program %s", program.id)
        return None


def week_text(week: dict, rows: list[StoredWorkout]) -> str:
    lines = [f"*השבוע הבא מוכן* · שבוע {week['week']} מתוך {week['of']}, {PHASE_HE[week['phase']]}"]
    lines += [f"   {DAY_NAMES_HE[week_index(r.scheduled_for)]}: {r.name}" for r in rows if r.status != "removed"]
    return "\n".join(lines)


