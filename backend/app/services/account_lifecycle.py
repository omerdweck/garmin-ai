"""
Account state transitions: what "connected", "disconnected" and "deleted"
actually mean, kept out of the bot handlers so the rules live in one
readable place rather than being spread across button callbacks.

The states a person can be in:

  UNKNOWN        no User row at all -> full onboarding
  NEEDS_TERMS    User exists but never accepted the terms -> blocked
  NEEDS_LINK     terms accepted, but no Garmin account (never linked, or
                 the token was rejected by Garmin and removed) -> asks for
                 the password again, but not for the terms
  DISCONNECTED   user paused it themselves; token still stored -> one-tap
                 reconnect, no password
  ACTIVE         normal use

Deliberate asymmetry between the two ways a link can end:
  - the user disconnecting is reversible, so the token is kept
  - Garmin rejecting the token is not, so the row goes (the user's data
    and terms acceptance still stay - only the credential is gone)
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlmodel import Session, SQLModel, delete, select

# Imported for their side effect on SQLModel.metadata: _user_owned_tables
# reads the table registry, and a model that no module has imported is not
# in it - which would silently skip that table on account deletion.
import app.models  # noqa: F401

from app.core import clock
from app.services import audit
from app.models.garmin_account import GarminAccount
from app.models.join_request import JoinRequest
from app.models.user import User
from app.models.web_auth import AuthToken, WebSignup


class AccountState(str, Enum):
    UNKNOWN = "unknown"
    NEEDS_TERMS = "needs_terms"
    NEEDS_LINK = "needs_link"
    DISCONNECTED = "disconnected"
    ACTIVE = "active"


def get_account(session: Session, user_id: int) -> Optional[GarminAccount]:
    return session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()


def find_user_by_chat(session: Session, chat_id: int) -> Optional[User]:
    return session.exec(select(User).where(User.telegram_chat_id == chat_id)).first()


def state_of(session: Session, user: User) -> AccountState:
    """
    Single source of truth for 'what is this person allowed to do right now'.

    Takes the user, not a Telegram chat id: whether someone is active is a
    fact about them, not about the door they came in through. Background
    work (summaries, coach messages) asks this for every user, including
    ones who only use the website and have no chat id at all.
    """
    if user.terms_accepted_at is None:
        return AccountState.NEEDS_TERMS

    account = get_account(session, user.id)
    if account is None:
        return AccountState.NEEDS_LINK
    if account.disconnected_at is not None:
        return AccountState.DISCONNECTED

    return AccountState.ACTIVE


def resolve_state(session: Session, chat_id: int) -> tuple[AccountState, Optional[User]]:
    """The bot's way in: the same answer as state_of, found by Telegram chat id."""
    user = find_user_by_chat(session, chat_id)
    if user is None:
        return AccountState.UNKNOWN, None
    return state_of(session, user), user


def disconnect(session: Session, user_id: int) -> None:
    """User-initiated pause. Keeps the token and every row of their data."""
    account = get_account(session, user_id)
    if account is not None:
        account.disconnected_at = datetime.now(timezone.utc)
        session.add(account)
        session.commit()
        audit.record(session, audit.GARMIN_PAUSED, user_id=user_id)


def reconnect(session: Session, user_id: int) -> bool:
    """
    Reverses a disconnect. Returns True if the stored data is already
    current for today, so the caller can skip an unnecessary Garmin round
    trip - re-syncing data we already hold just spends time and adds load
    against Garmin's rate limits for no new information.
    """
    account = get_account(session, user_id)
    if account is None:
        return False

    account.disconnected_at = None
    session.add(account)
    session.commit()
    audit.record(session, audit.GARMIN_RESUMED, user_id=user_id)

    return account.last_sync_at is not None and clock.utc_to_local_date(account.last_sync_at) == clock.today()


def _user_owned_tables() -> list:
    """
    Every table carrying a user_id, ordered children-first.

    Derived from the model metadata rather than hardcoded. The hardcoded
    version was a standing trap: adding training_plan silently broke account
    deletion, because there is no ON DELETE CASCADE to fall back on and a
    forgotten table makes Postgres reject the parent delete outright. The
    user's "delete my account" button stayed broken until someone pressed it.

    sorted_tables is in dependency order - parents before children - so
    reversing it is exactly the order a delete has to run in.
    """
    return [
        table
        for table in reversed(SQLModel.metadata.sorted_tables)
        if table.name != "user" and "user_id" in table.c
    ]


def delete_user_completely(session: Session, user_id: int) -> Optional[int]:
    """
    Erases everything we hold about a user, after which they're
    indistinguishable from someone who never used the bot - including the
    owner's approval. Someone who deletes their account and comes back goes
    through the join request again, exactly like a stranger would.

    Any future table with a user_id column is picked up automatically - see
    _user_owned_tables for why that is derived rather than listed by hand.
    The join request is the one exception that must be named: it is keyed by
    telegram_chat_id, because it exists before a User row does. The website
    signup carries a user_id once approved, so the sweep removes it too, and
    that person also starts again from a new request.

    Returns the deleted user's chat id, so the bot can also drop whatever it
    holds about that chat in memory.
    """
    user = session.get(User, user_id)
    chat_id = user.telegram_chat_id if user is not None else None

    # The email-verification links of this person's website signup point at
    # the signup, not the user, so the user_id sweep below cannot see them -
    # and they would block deleting the signup itself.
    signup_ids = select(WebSignup.id).where(WebSignup.user_id == user_id)
    session.exec(delete(AuthToken).where(AuthToken.signup_id.in_(signup_ids)))

    for table in _user_owned_tables():
        session.exec(delete(table).where(table.c.user_id == user_id))

    if chat_id is not None:
        session.exec(delete(JoinRequest).where(JoinRequest.telegram_chat_id == chat_id))

    if user is not None:
        session.delete(user)

    session.commit()
    # No user id: the account is gone, and this row must not tie back to it.
    if user is not None:
        audit.record(session, audit.ACCOUNT_DELETED)
    return chat_id
