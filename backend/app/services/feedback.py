"""
Members' feedback and ideas, and the owner's answer (models/feedback.py).

Sending: the bot (bot/feedback.py) and the website (routers/feedback.py,
through the worker) both call submit(), then the owner's phone hears of it
(tasks.admin_notice_task). At most DAILY_LIMIT a day per member, counted in
Redis, so a stuck finger or a script can't fill the inbox.

Answering: reply() stores the answer and sends it to the member through
delivery.notify - Telegram if they have it, the website's notifications
screen always, their phone if they turned that on. Plain text both ways:
what either side typed is never read as formatting.
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Session

from app.models.feedback import CATEGORIES, CHANNELS, MAX_TEXT, STATUSES, Feedback
from app.models.user import User
from app.models.web_auth import naive_now
from app.services import rate_limit

DAILY_LIMIT = 5
LABELS = {"bug": "🐞 באג", "idea": "💡 רעיון", "other": "💬 אחר"}
TOO_MANY = f"אפשר לשלוח עד {DAILY_LIMIT} משובים ביום. תודה! נסה שוב מחר."


class FeedbackError(ValueError):
    """A message for the member: shown as is."""


def clean(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise FeedbackError("כתוב כמה מילים לפני השליחה.")
    if len(text) > MAX_TEXT:
        raise FeedbackError(f"עד {MAX_TEXT} תווים, בבקשה.")
    return text


def submit(
    session: Session, user_id: int, channel: str, category: str, text: str, context: Optional[str] = None
) -> Feedback:
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
    if category not in CATEGORIES:
        raise FeedbackError("בחר סוג: באג, רעיון או אחר.")
    text = clean(text)
    if not rate_limit.hit(f"feedback:{user_id}", DAILY_LIMIT, window_seconds=24 * 3600):
        raise FeedbackError(TOO_MANY)
    item = Feedback(
        user_id=user_id, channel=channel, category=category, text=text,
        context=(context or None) and context[:32],
    )
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def who(user: Optional[User]) -> str:
    if user is None:
        return "משתמש שנמחק"
    return user.display_name or (f"@{user.telegram_username}" if user.telegram_username else f"משתמש {user.id}")


def notice(session: Session, item: Feedback) -> str:
    """The owner's phone notification: who, what kind, and the start of it."""
    snippet = item.text if len(item.text) <= 120 else item.text[:117].rstrip() + "…"
    return f"{LABELS[item.category]} חדש מ{who(session.get(User, item.user_id))}: {snippet}"


def set_status(session: Session, feedback_id: int, status: str) -> bool:
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    item = session.get(Feedback, feedback_id)
    if item is None:
        return False
    item.status = status
    session.add(item)
    session.commit()
    return True


def reply_text(item: Feedback) -> str:
    original = item.text if len(item.text) <= 200 else item.text[:197].rstrip() + "…"
    return f"💬 תשובה למשוב ששלחת:\n«{original}»\n\n{item.admin_reply}"


def reply(session: Session, feedback_id: int, text: str, now: Optional[datetime] = None) -> Optional[Feedback]:
    """Stores the answer and marks it done; the caller sends it (tasks.feedback_reply_task)."""
    item = session.get(Feedback, feedback_id)
    if item is None:
        return None
    item.admin_reply = clean(text)
    item.replied_at = now or naive_now()
    item.status = "done"
    session.add(item)
    session.commit()
    session.refresh(item)
    return item
