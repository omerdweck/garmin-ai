"""
Connecting Garmin from the website: the two halves of the handoff.

  website (web_rw, public key only)        worker (owner role, private key)
  ---------------------------------        --------------------------------
  login_to_garmin(email, password)
  hand_off(): seal + INSERT  ---------->   adopt(): open, Fernet-encrypt,
  queue adopt_garmin_handoff_task          upsert garmin_account, delete row

The password exists only inside the website's request, on its way to
Garmin. It is never written anywhere, and never passes through the queue
(Celery arguments sit in Redis).
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import delete, insert
from sqlmodel import Session, select

from app.core import sealed
from app.core.config import settings
from app.core.crypto import encrypt
from app.services import audit
from app.models.garmin_account import GarminAccount
from app.models.garmin_handoff import GarminTokenHandoff
from app.models.user import User
from app.models.web_auth import naive_now


class HandoffNotConfigured(RuntimeError):
    """No public key on the website, or no private key on the worker."""


def is_configured() -> bool:
    return bool(settings.garmin_handoff_public_key)


def hand_off(session: Session, user_id: int, token_bundle: str, summary_hour: Optional[int]) -> None:
    """Website side. A plain INSERT with no RETURNING: web_rw may not read this table."""
    if not is_configured():
        raise HandoffNotConfigured("GARMIN_HANDOFF_PUBLIC_KEY is not set")
    # No RETURNING (see the model): web_rw may write here, not read.
    session.connection().execute(
        insert(GarminTokenHandoff.__table__).values(
            user_id=user_id,
            sealed_token=sealed.seal(settings.garmin_handoff_public_key, token_bundle),
            summary_hour=summary_hour,
            created_at=naive_now(),
        )
    )
    session.commit()


@dataclass
class Adopted:
    first_link: bool  # no Garmin account before: a new member, worth telling the owner


def adopt(session: Session, user_id: int) -> Optional[Adopted]:
    """
    Worker side. Takes the newest handoff for the user and drops the rest.
    None if there was nothing to take (a duplicate task, or already taken).
    A blob that won't open raises SealError after the rows are dropped, so
    a bad one can't be retried forever.
    """
    if not settings.garmin_handoff_private_key:
        raise HandoffNotConfigured("GARMIN_HANDOFF_PRIVATE_KEY is not set")
    newest = session.exec(
        select(GarminTokenHandoff)
        .where(GarminTokenHandoff.user_id == user_id)
        .order_by(GarminTokenHandoff.id.desc())
    ).first()
    if newest is None:
        return None
    blob, summary_hour = newest.sealed_token, newest.summary_hour
    session.exec(delete(GarminTokenHandoff).where(GarminTokenHandoff.user_id == user_id))
    session.commit()

    token_bundle = sealed.open_sealed(settings.garmin_handoff_private_key, blob)

    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
    first_link = account is None
    if account is None:
        account = GarminAccount(user_id=user_id, encrypted_token=encrypt(token_bundle))
    else:
        account.encrypted_token = encrypt(token_bundle)
        account.linked_at = datetime.now(timezone.utc)
        # Connecting again is also how a paused account comes back.
        account.disconnected_at = None
        account.last_sync_error = None
    session.add(account)

    user = session.get(User, user_id)
    if user is not None and summary_hour is not None and user.daily_summary_hour is None:
        user.daily_summary_hour = summary_hour
        session.add(user)
    session.commit()
    audit.record(session, audit.GARMIN_CONNECTED, user_id=user_id, detail={"via": "web", "first": first_link})
    return Adopted(first_link=first_link)
