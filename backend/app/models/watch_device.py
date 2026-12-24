"""
A watch running our Connect IQ app, linked to one member.

The watch holds a random secret and sends it with every request; only its
SHA-256 is stored, so a leaked database is not a pile of working watches.
Revoking sets revoked_at: the next request from that watch gets a 401 and it
goes back to the pairing screen.

Times are naive UTC, the convention of the login tables (models/web_auth.py).
The two dates are Israeli calendar days (core/clock.py).
"""

from datetime import date as date_type
from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now


class WatchDevice(SQLModel, table=True):
    __tablename__ = "watch_device"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    token_hash: str = Field(unique=True, index=True)
    # The model as the watch reports it, so the member recognises it in the list.
    name: str = Field(max_length=60)
    created_at: datetime = Field(default_factory=naive_now)
    last_used_at: datetime = Field(default_factory=naive_now)
    revoked_at: Optional[datetime] = None

    # The last morning this watch asked for its morning check, and the last
    # one it was given an alert. Together they keep the same news from
    # arriving on the wrist and on the phone (services/coach_events.py).
    last_morning_on: Optional[date_type] = None
    last_alert_on: Optional[date_type] = None
