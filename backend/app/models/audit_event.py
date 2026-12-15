"""
The security log: who did something sensitive to an account, when, and
from where. Logins (and failed ones), password resets, linking Telegram and
the website, Garmin connected or cut, sessions ended, accounts deleted.

Kept apart from the application log on purpose. The container logs rotate
and mix everything together; this table answers "was it really me who
logged in on Tuesday?" months later, and the owner can read it in the bot.

What it never holds: passwords, tokens, or the email address typed into a
failed login - an attacker trying addresses would otherwise fill our
database with other people's emails. Deleting an account deletes its rows
here too, like every other table with a user_id (account_lifecycle): the
promise is that nothing about the person remains. What stays is a single
"an account was deleted" row with no user id, so the owner still sees that
it happened. `user_id` has no foreign key, so that row can be written.

Rows older than RETENTION_DAYS are deleted every night.
"""

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now  # noqa: F401 - re-exported for audit.py

RETENTION_DAYS = 180


def cutoff() -> datetime:
    return naive_now() - timedelta(days=RETENTION_DAYS)


class AuditEvent(SQLModel, table=True):
    __tablename__ = "audit_event"

    id: Optional[int] = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=naive_now, index=True)
    user_id: Optional[int] = Field(default=None, index=True)
    event: str = Field(max_length=40, index=True)
    ip: Optional[str] = Field(default=None, max_length=64)
    # Small, fixed facts about the event (a session id, how many sessions
    # ended, which channel). Never free text from a request.
    detail: Optional[dict] = Field(default=None, sa_column=Column(JSONB))
