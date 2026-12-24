"""
Where an unprompted message goes: every channel the user has.

Summaries, reminders, records, warnings - all of them used to be written as
"send it to Telegram, then copy it to the notifications screen", and all of
them returned early for a user with no Telegram chat. That made the channel
decide whether a feature ran at all: a website-only user would never get a
daily summary, not because it could not be delivered but because it was
never written.

The rule now: the work that decides a message should exist and writes it
runs for every active user. Only this last step looks at channels:
  - the notifications screen, always - it is the website's inbox, and the
    Mini App's bell for Telegram users
  - one buzz, never two: a phone notification on every device where the
    user turned notifications on in the app (services/push.py), or else
    Telegram, if the user has a chat with the bot. Telegram also steps in
    when no device could be reached (the app was removed, say).

Replies to something the user just did in the bot (a sync they pressed, a
workout they sent to the watch) are not unprompted messages and do not come
through here: they answer in the channel that asked.
"""

import logging
from typing import Optional

from sqlmodel import Session

from app.core.telegram_client import send_telegram_message
from app.models.user import User
from app.services import notifications, push

logger = logging.getLogger(__name__)


def notify(
    session: Session,
    user: User,
    text: str,
    *,
    kind: str,
    source_key: str,
    link: Optional[dict] = None,
    reply_markup=None,
    markdown: bool = True,
) -> None:
    """
    To Telegram alone (no device has notifications on): sent first, then
    recorded. A Telegram failure raises before anything is recorded, so a
    retried task sends it again rather than leaving a notification for a
    message that never went out. `source_key` makes the notification
    idempotent, so that retry cannot record it twice.
    """
    in_app = push.has_device(session, user.id)
    if not in_app and user.telegram_chat_id is not None:
        # markdown=False for text a person typed (a feedback reply): a stray `*` would break it.
        send_telegram_message(user.telegram_chat_id, text, markdown=markdown, reply_markup=reply_markup)
    # Pushed only the first time it is recorded: a retried task that already
    # got this far must not buzz the phone again.
    new = notifications.record_safely(session, user.id, kind, text, source_key, link)
    if in_app and new:
        push_or_telegram(session, user, text, notifications.shown_link(kind, link), source_key,
                         markdown=markdown, reply_markup=reply_markup)


def push_or_telegram(session: Session, user: User, text: str, link: Optional[dict], tag: str,
                     *, markdown: bool = True, reply_markup=None) -> None:
    """
    For a user with the app on some device: there, and to Telegram only if no
    device took it. Never raises - the message is already on the notifications
    screen, and a retry would find it recorded and stop.
    """
    if push.send_to_user(session, user.id, text, link, tag=tag) or user.telegram_chat_id is None:
        return
    try:
        send_telegram_message(user.telegram_chat_id, text, markdown=markdown, reply_markup=reply_markup)
    except Exception:
        logger.warning("Neither the app nor Telegram took a message for user %s", user.id, exc_info=True)
