"""
How often each member used the service, per hour and per channel.

Counted in Redis on every bot update and every page request
(services/activity.py), and copied here every 15 minutes, so the hot path
never writes to the database. One row per (member, hour, channel): enough
for "who is active", the busy hours of the week and the bot vs. website
split, without storing what anyone did.

Times are UTC, like every other timestamp in the database; the admin
reports turn them into Israel time when they group by day or hour.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

# Where a request came from. "bot": a Telegram update; "miniapp": the page
# opened inside Telegram; "web": the website in a browser; "watch": the watch app.
CHANNELS = ("bot", "miniapp", "web", "watch")


class ActivityHour(SQLModel, table=True):
    __tablename__ = "activity_hour"
    __table_args__ = (UniqueConstraint("user_id", "hour", "channel", name="uq_activity_hour"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    hour: datetime = Field(index=True)
    channel: str = Field(max_length=16)
    requests: int = 0
