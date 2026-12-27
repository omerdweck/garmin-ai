"""
A goal and the road to it: weeks grouped into phases, with how much to train
in each. The workouts themselves are built a week at a time from `template`
(services/program_week.py), so nobody fixes today the paces of five months
from now.

At most one active program and one waiting for approval per athlete.
"""

from datetime import date as date_type
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core import clock

PROPOSED, ACTIVE, ENDED, REJECTED = "proposed", "active", "ended", "rejected"


class TrainingProgram(SQLModel, table=True):
    __tablename__ = "training_program"
    __table_args__ = (
        Index("uq_training_program_proposed", "user_id", unique=True, postgresql_where=text("status = 'proposed'")),
        Index("uq_training_program_active", "user_id", unique=True, postgresql_where=text("status = 'active'")),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    status: str = PROPOSED
    # 1, and one more for every program that replaced this athlete's last.
    version: int = 1
    goal: dict = Field(sa_column=Column(JSONB, nullable=False))      # training_program.Goal
    outline: dict = Field(sa_column=Column(JSONB, nullable=False))   # phases, checkpoints, assessment
    # What the athlete was doing when it was proposed, measured by the code.
    starting_point: dict = Field(sa_column=Column(JSONB, nullable=False))
    # The week in force: [{"day": 0-6, "role": ..., "spec": {...}}], the volume
    # (percent of week one) it was written for, and the phase it belongs to.
    template: list = Field(sa_column=Column(JSONB, nullable=False))
    template_volume: int = 100
    template_phase: int = 0
    starts_on: date_type  # always a Sunday
    weeks: int
    created_at: datetime = Field(default_factory=clock.now_utc)
    approved_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
