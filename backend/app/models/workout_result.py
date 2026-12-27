"""
What an athlete actually did, next to what was planned for it.

One row per performed workout, planned or not. The plan is copied in
(`planned`) as it stood when the workout started: a later edit must not
change the answer to "did I do what I was asked to?". What was done lives in
`activity` and is what every total is computed from; this never feeds one.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.core import clock


class WorkoutResult(SQLModel, table=True):
    __tablename__ = "workout_result"
    __table_args__ = (
        UniqueConstraint("activity_id", name="uq_workout_result_activity"),
        # One planned workout is fulfilled at most once.
        UniqueConstraint("workout_id", name="uq_workout_result_workout"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    # The one cascade in this schema: a workout deleted in Garmin or by hand
    # takes its result along, from every place that deletes one.
    activity_id: int = Field(foreign_key="activity.id", ondelete="CASCADE")
    workout_id: Optional[int] = Field(default=None, foreign_key="workout.id")
    # workout_match: garmin_id / same_day / other_day / extra, or corrected
    # when the athlete said which workout it was.
    method: str
    planned: Optional[dict] = Field(default=None, sa_column=Column(JSONB(none_as_null=True)))
    verdict: Optional[str] = None  # workout_check; None for an unplanned workout
    checks: Optional[dict] = Field(default=None, sa_column=Column(JSONB(none_as_null=True)))
    rules_version: int
    updated_at: datetime = Field(default_factory=clock.now_utc)
