"""
The website's login tables. The bot needs none of them: Telegram itself
vouches for who is writing.

  web_signup  - someone who asked to join through the website, before they
                are a User. Mirrors join_request: no User row exists until
                the owner approves, so the user count, quotas and deletion
                keep meaning exactly what they say.
  auth_token  - one-time links sent by email (verify the address, reset a
                password). Only a hash is stored.
  web_session - one logged-in browser. Holds the hash of its refresh token,
                so a session can be ended from the server ("log out
                everywhere", or after a password reset).

Every timestamp here is naive UTC. These rows are compared against "now"
constantly, and mixing aware and naive datetimes raises in Python; one
convention for the whole module removes that whole class of bug.
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.core import clock


def naive_now() -> datetime:
    """Naive UTC, the convention for every table in this module."""
    return clock.now_utc().replace(tzinfo=None)


# web_signup.status
SIGNUP_UNVERIFIED = "unverified"  # registered, email link not opened yet
SIGNUP_PENDING = "pending"  # email verified, waiting for the owner
SIGNUP_APPROVED = "approved"  # a User row now exists
SIGNUP_REJECTED = "rejected"
# An existing (Telegram) member adding a website login to their own account:
# user_id is set from the start, and verifying the email completes it - no
# owner approval, the account is already approved.
SIGNUP_LINKING = "linking"

# auth_token.purpose
PURPOSE_VERIFY_EMAIL = "verify_email"
PURPOSE_RESET_PASSWORD = "reset_password"
PURPOSE_LINK_TELEGRAM = "link_telegram"  # sent by the bot to a member's own chat
PURPOSE_LINK_WEB = "link_web"  # made by the website for a logged-in member, opened in the bot


class WebSignup(SQLModel, table=True):
    __tablename__ = "web_signup"

    id: Optional[int] = Field(default=None, primary_key=True)
    # Lower-cased before it is stored, so "Dana@x.com" and "dana@x.com" are
    # one person and the unique index means what it should.
    email: str = Field(unique=True, index=True)
    password_hash: str
    # Chosen by the requester, so it is shown to the owner but is not
    # identity - the verified email is.
    display_name: str
    status: str = Field(default=SIGNUP_UNVERIFIED, index=True)

    # The terms are accepted on the signup form, before anything is stored
    # about the person beyond what is needed to answer them.
    terms_accepted_at: datetime
    requested_at: datetime = Field(default_factory=naive_now)
    email_verified_at: Optional[datetime] = Field(default=None)
    decided_at: Optional[datetime] = Field(default=None)
    # The User created on approval, so a decision can be traced afterwards.
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")


class AuthToken(SQLModel, table=True):
    __tablename__ = "auth_token"

    id: Optional[int] = Field(default=None, primary_key=True)
    purpose: str = Field(index=True)
    # SHA-256 of the token in the link. The link itself is never stored: a
    # leaked database must not be a pile of working password-reset links.
    token_hash: str = Field(unique=True, index=True)
    # Exactly one of the two: email verification happens before there is a
    # User, password reset only after.
    signup_id: Optional[int] = Field(default=None, foreign_key="web_signup.id", index=True)
    user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    created_at: datetime = Field(default_factory=naive_now)
    expires_at: datetime
    used_at: Optional[datetime] = Field(default=None)


class WebSession(SQLModel, table=True):
    __tablename__ = "web_session"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    # SHA-256 of the current refresh token. Replaced on every refresh
    # (rotation); the previous hash is kept to recognise a stolen token
    # being replayed after the real browser already used it.
    refresh_hash: str = Field(unique=True, index=True)
    previous_refresh_hash: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=naive_now)
    last_used_at: datetime = Field(default_factory=naive_now)
    expires_at: datetime
    revoked_at: Optional[datetime] = Field(default=None)
    # Shown in a future "your devices" list. Cut short: it is whatever the
    # browser chose to send, and only meant to be recognisable.
    user_agent: Optional[str] = Field(default=None, max_length=200)
