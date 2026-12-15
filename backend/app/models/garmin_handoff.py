"""
A Garmin token on its way from the website to the worker.

The website logs in to Garmin and writes the token here sealed with the
worker's public key (core/sealed.py). The worker opens it, stores it in
garmin_account under the usual Fernet encryption, and deletes the row - a
row lives for a second or two.

web_rw may only INSERT here: it can't read back what it wrote, let alone
anyone else's. The worker's role reads and deletes.
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now


class GarminTokenHandoff(SQLModel, table=True):
    __tablename__ = "garmin_token_handoff"
    # SQLAlchemy would add RETURNING id to every insert, and RETURNING is a
    # read - which web_rw is refused here, on purpose.
    __table_args__ = {"implicit_returning": False}

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    sealed_token: str
    # The daily summary hour picked on the same form; applied only if the
    # member has none yet, so reconnecting never overrides a setting.
    summary_hour: Optional[int] = Field(default=None)
    created_at: datetime = Field(default_factory=naive_now)
