"""The circle at the top of the app: a member's own picture, or the initials they chose."""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Column, LargeBinary
from sqlmodel import Field, SQLModel


class UserAvatar(SQLModel, table=True):
    __tablename__ = "user_avatar"

    user_id: int = Field(foreign_key="user.id", primary_key=True)
    # A small square the browser already resized; None = show initials.
    image: Optional[bytes] = Field(default=None, sa_column=Column(LargeBinary, nullable=True))
    # Latin letters. None = the page works them out from the name.
    initials: Optional[str] = Field(default=None, max_length=3)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
