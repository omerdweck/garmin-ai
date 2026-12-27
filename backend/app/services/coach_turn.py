"""
One question to the coach, from any channel.

The bot and the website both come through here, so both get the same three
guarantees in the same order:

  1. One turn per user at a time, across every process. The bot already
     queues one person's Telegram messages behind each other, but only
     inside its own process - a question sent from the website at the same
     moment runs in a Celery worker, which that queue cannot see. Two turns
     side by side would both pass the quota check before either was
     counted, and would store their question/answer pairs interleaved, so
     the next turn replays a conversation that never happened. The lock is
     in Redis for the same reason the sync lock is: it must be visible to
     every process.
  2. The quota is checked inside the lock, so it is counted per person
     across channels - 30 messages a day means 30 in total, not 30 in each.
  3. The conversation is the user's, not the channel's (see chat_with_coach).
"""

import logging
from typing import Callable, Optional

from sqlmodel import Session

from app.core.claude_client import chat_with_coach
from app.db.session import engine
from app.models.chat_message import CHANNEL_TELEGRAM
from app.models.user import User
from app.services.sync_lock import coach_lock, release
from app.services.usage_limits import check_quota

logger = logging.getLogger(__name__)

# How long a second question waits for the first one to finish before giving
# up. Long enough for an ordinary turn, short enough that nobody is left
# staring at a spinner because an earlier turn is stuck.
COACH_LOCK_WAIT_SECONDS = 90


class CoachBusy(Exception):
    """The same user's previous question is still being answered."""


def run_coach_turn(
    user_id: int, text: str, channel: str = CHANNEL_TELEGRAM, on_text: Optional[Callable[[str], None]] = None
) -> tuple[str, set[str]]:
    """
    Blocking - call it from a worker thread or a Celery task, never from the
    event loop. Raises CoachBusy, QuotaExceeded, or the Claude errors that
    chat_with_coach raises; the caller turns each into its own message.
    """
    lock = coach_lock(user_id)
    if not lock.acquire(blocking=True, blocking_timeout=COACH_LOCK_WAIT_SECONDS):
        logger.warning("Coach turn for user %s waited %ss for the previous one", user_id, COACH_LOCK_WAIT_SECONDS)
        raise CoachBusy()
    try:
        # A fresh session per turn: SQLModel sessions are not safe to share
        # across threads, and this runs in whichever thread called it.
        with Session(engine) as session:
            user = session.get(User, user_id)
            if user is None:
                raise LookupError(f"user {user_id} no longer exists")
            # Before the call, not after: a ceiling enforced afterwards has
            # already spent the money it exists to protect.
            check_quota(session, user)
            return chat_with_coach(session, user, text, channel=channel, on_text=on_text)
    finally:
        release(lock)
