"""
Opening a user's Garmin session - the only way the app should do it.

Why this exists: Garmin rotates refresh tokens. Each refresh returns a new
refresh token and retires the one it was made with. The library keeps the
new pair only in memory unless it loaded them from a file, so before this
module every refresh was thrown away when the task ended, and the next task
loaded the retired token from the database. Garmin rejected it, the sync
deleted the account and told the user to reconnect - two or three days
after every link, for every user.

So every refresh goes through `_guard`, which:

1. Takes a per-user Redis lock. Two processes refreshing with the same
   refresh token at once would have the second one rejected, and the bot,
   the API and several worker processes all open sessions independently.
2. Re-reads the stored token under that lock. If another process already
   refreshed, it adopts that token instead of spending a retired one.
3. Saves the new token to the database the moment the refresh succeeds,
   not at the end of the task, so a task that crashes later loses nothing.
"""

import logging

import redis
from sqlmodel import Session, select

from app.core.crypto import decrypt, encrypt
from app.core.garmin_client import (
    Garmin,
    load_tokens,
    resume_garmin_session,
    session_tokens,
    tokens_expire_soon,
)
from app.db.session import engine
from app.models.garmin_account import GarminAccount
from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

# A refresh is one HTTPS request with a 30 s timeout; the lock only has to
# outlast that. It expires on its own if its holder dies.
TOKEN_LOCK_TIMEOUT_SECONDS = 90
# How long to wait for another process's refresh before going ahead anyway.
TOKEN_LOCK_WAIT_SECONDS = 45


def _token_lock(user_id: int):
    return _redis().lock(
        f"garmin-token-lock:{user_id}",
        timeout=TOKEN_LOCK_TIMEOUT_SECONDS,
        blocking_timeout=TOKEN_LOCK_WAIT_SECONDS,
    )


def _stored_tokens(user_id: int):
    with Session(engine) as db:
        account = db.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
        return decrypt(account.encrypted_token) if account is not None else None


def _store_tokens(user_id: int, bundle: str) -> None:
    with Session(engine) as db:
        account = db.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
        if account is None:
            return  # unlinked meanwhile - nothing to keep it for
        account.encrypted_token = encrypt(bundle)
        db.add(account)
        db.commit()


def _guard(user_id: int):
    def guard(client: Garmin, refresh) -> None:
        lock = _token_lock(user_id)
        try:
            locked = lock.acquire()
        except redis.RedisError:
            # Without Redis there is no cross-process lock, but saving the new
            # token is still what keeps the account alive - so carry on.
            logger.warning("No Redis for the Garmin token lock of user %s", user_id, exc_info=True)
            locked = False
        try:
            stored = _stored_tokens(user_id)
            if stored is not None and stored != session_tokens(client):
                # Someone refreshed since this session was opened. Their token
                # is the live one; ours may already be retired.
                load_tokens(client, stored)
                if not tokens_expire_soon(client):
                    return

            before = session_tokens(client)
            refresh()
            after = session_tokens(client)
            if after != before:
                _store_tokens(user_id, after)
                logger.info("Saved a refreshed Garmin token for user %s", user_id)
        finally:
            if locked:
                try:
                    lock.release()
                except Exception:  # noqa: BLE001 - expired on its own; nothing to free
                    pass

    return guard


def open_garmin(user_id: int, encrypted_token: str) -> Garmin:
    """
    resume_garmin_session for a stored account, with refreshed tokens kept.
    Raises the same GarminAuthError / GarminRateLimitError it does.
    """
    return resume_garmin_session(decrypt(encrypted_token), refresh_guard=_guard(user_id))
