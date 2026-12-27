"""
What happened to a planned workout, one row per change: who did it, where,
and the workout before and after. The `workout` row only holds the latest
version, so without this nobody could say what was planned when the athlete
actually started - or that they changed it themselves.

Rows are only ever added.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core import clock

CREATED, APPROVED, SENT, REJECTED = "created", "approved", "sent", "rejected"
MOVED, EDITED, REPLACED, DELETED = "moved", "edited", "replaced", "deleted"

BY_USER, BY_COACH = "user", "coach"
VIA_WEB, VIA_BOT, VIA_CHAT = "web", "bot", "chat"
# A regular week: approved with the program it belongs to, not one by one.
VIA_PROGRAM = "program"


class WorkoutChange(SQLModel, table=True):
    __tablename__ = "workout_change"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    workout_id: int = Field(foreign_key="workout.id", index=True)
    kind: str
    actor: str
    via: str
    # workout_changes.snapshot(); None before the workout existed.
    before: Optional[dict] = Field(default=None, sa_column=Column(JSONB(none_as_null=True)))
    after: Optional[dict] = Field(default=None, sa_column=Column(JSONB(none_as_null=True)))
    # The athlete's own words, when they gave a reason.
    reason: Optional[str] = None
    # When a new version took this one's place: that version.
    replaced_by: Optional[int] = Field(default=None, index=True)
    at: datetime = Field(default_factory=clock.now_utc)
