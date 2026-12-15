"""
A browser that agreed to receive phone notifications (Web Push).

One row per device: the address the browser's push service gave us
(`endpoint`) and the two keys a message is encrypted with. They identify a
browser, not a person, so the same user may have several - a phone and a
laptop - and a stale one is dropped the first time the push service says
it is gone (services/push.py).

Written by the public website process (web_rw may insert and delete here,
nowhere else); read by the worker, which sends.
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now


class PushSubscription(SQLModel, table=True):
    __tablename__ = "push_subscription"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    endpoint: str = Field(unique=True, max_length=1000)
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)
    user_agent: Optional[str] = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=naive_now)
    last_sent_at: Optional[datetime] = Field(default=None)
