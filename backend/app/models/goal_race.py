"""
The race a member is training for: what the goals tab counts down to.

One per member - it answers "what am I training for right now". The free-text
training_goal on User stays: it belongs to the coach's conversation and need
not be a race at all.
"""

from datetime import date, datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel


class GoalRace(SQLModel, table=True):
    __tablename__ = "goal_race"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True, unique=True)
    name: str = Field(max_length=80)
    race_date: date
    distance_m: int
    # None: the member only wants to finish.
    target_seconds: Optional[int] = None
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
