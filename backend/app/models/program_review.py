"""
One Saturday of a program: what was measured, what was decided about the week
ahead, and - when a change was proposed - the week before and after it. What
the athlete answered is kept, so a proposal they turned down isn't repeated.
"""

from datetime import date as date_type
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core import clock

# NOTHING: no change was proposed. KEPT: proposed, and the athlete kept the regular week.
NOTHING, WAITING, ACCEPTED, KEPT = "nothing", "waiting", "accepted", "kept"


class ProgramReview(SQLModel, table=True):
    __tablename__ = "program_review"
    # One decision a week, whatever runs twice.
    __table_args__ = (UniqueConstraint("program_id", "week_start", name="uq_program_review_week"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    program_id: int = Field(foreign_key="training_program.id", index=True)
    week_start: date_type  # the Sunday of the week it is about
    decision: str  # weekly_decision: continue / advance / ease / adapt / no_info
    reason: str
    signals: dict = Field(sa_column=Column(JSONB, nullable=False))
    # [{"id", "slot", "day", "role", "spec"}]: the calendar row, and the place in the program's template.
    before: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    after: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    text: str
    lasting: bool = False
    status: str = NOTHING
    created_at: datetime = Field(default_factory=clock.now_utc)
    answered_at: Optional[datetime] = None
