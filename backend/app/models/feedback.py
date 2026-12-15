"""
Feedback and ideas a member sends to the owner, from the bot or the website.

Written by the bot (full role) or by the worker for the website; the web
roles get nothing on this table. Shown to the owner on the dashboard
(services/admin_reports.feedback) and answered from there: the reply goes
back to the member in the bot and on the website.
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now

CATEGORIES = ("bug", "idea", "other")
CHANNELS = ("bot", "web")
STATUSES = ("new", "read", "done")
MAX_TEXT = 2000


class Feedback(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    channel: str = Field(max_length=8)
    category: str = Field(max_length=8)
    text: str = Field(max_length=MAX_TEXT)
    # Where it was sent from, e.g. "settings" or "coach": a hint, not trusted.
    context: Optional[str] = Field(default=None, max_length=32)
    created_at: datetime = Field(default_factory=naive_now, index=True)
    status: str = Field(default="new", max_length=8)
    admin_reply: Optional[str] = Field(default=None, max_length=MAX_TEXT)
    replied_at: Optional[datetime] = Field(default=None)
