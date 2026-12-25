"""
The key a member's phone widget reads with. One per member.

The widget runs outside the browser, so it cannot use the website's cookie:
it sends a long random key instead. Only the key's SHA-256 is stored. Making
a new key replaces the old one, and revoking sets revoked_at; either way the
old script gets a 401 from then on.

Times are naive UTC, the convention of the login tables (models/web_auth.py).
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now


class WidgetKey(SQLModel, table=True):
    __tablename__ = "widget_key"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", unique=True, index=True)
    key_hash: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=naive_now)
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
