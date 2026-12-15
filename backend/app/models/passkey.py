"""
A passkey: Face ID, a fingerprint or a security key in place of the
password on the website (WebAuthn). The device keeps the private key; we
keep only its public half, which can check a login but never make one - so
a leaked database row lets no one in.

The password stays as it was: a passkey is an extra way in, and losing the
phone that holds it locks no one out.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, LargeBinary
from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now


class Passkey(SQLModel, table=True):
    __tablename__ = "passkey"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    # The authenticator's own id for this credential; how a login names it.
    credential_id: bytes = Field(sa_column=Column(LargeBinary, unique=True, nullable=False, index=True))
    public_key: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    # Must keep rising on devices that count; one that goes back marks a
    # cloned authenticator (synced passkeys stay at 0, which is fine).
    sign_count: int = Field(default=0)
    # Recognisable in the list: "iPhone", "Chrome on Mac" - from the browser.
    name: str = Field(max_length=60)
    created_at: datetime = Field(default_factory=naive_now)
    last_used_at: Optional[datetime] = Field(default=None)
