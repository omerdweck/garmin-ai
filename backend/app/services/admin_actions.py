"""
What the owner can do from the dashboard, run by the worker (tasks.admin_*).

The same actions as /admin in the bot - change a daily limit, block, delete,
approve or reject a join request - with two differences: every one is
written to the security log with the admin who did it, and deleting needs
the member's name typed back, since a tap is easier to misplace than a typed
command. An admin can't be blocked or deleted from here: losing the only
admin would lock the dashboard with no way back in.
"""

from dataclasses import dataclass
from typing import Optional

from sqlmodel import Session

from app.core.config import settings
from app.models.user import User
from app.services import audit, signup_control, web_auth
from app.services.account_lifecycle import delete_user_completely
from app.services.feedback import who

MAX_LIMIT = 1000


class ActionError(ValueError):
    """A message for the owner: shown as is."""


def set_limit(session: Session, admin_id: int, user_id: int, limit: Optional[int]) -> User:
    """limit=None goes back to the default; 0 blocks the coach (the data stays)."""
    if limit is not None and not 0 <= limit <= MAX_LIMIT:
        raise ActionError(f"מכסה בין 0 ל־{MAX_LIMIT}.")
    user = session.get(User, user_id)
    if user is None:
        raise ActionError("המשתמש לא נמצא.")
    if limit == 0 and user.is_admin:
        raise ActionError("אי אפשר לחסום מנהל.")
    before = user.daily_message_limit
    user.daily_message_limit = limit
    session.add(user)
    session.commit()
    audit.record(
        session, audit.ADMIN_LIMIT, user_id=user.id,
        detail={"by": admin_id, "from": before, "to": limit, "default": settings.daily_message_limit},
    )
    return user


def delete_member(session: Session, admin_id: int, user_id: int, confirm: str) -> str:
    user = session.get(User, user_id)
    if user is None:
        raise ActionError("המשתמש לא נמצא.")
    if user.is_admin or user.id == admin_id:
        raise ActionError("אי אפשר למחוק מנהל מהלוח.")
    name = who(user)
    if (confirm or "").strip() not in {name, str(user.id)}:
        raise ActionError("השם שהקלדת לא תואם. כלום לא נמחק.")
    delete_user_completely(session, user.id)
    # user_id None: the member's own rows, this log's included, are gone.
    audit.record(session, audit.ADMIN_DELETE, detail={"by": admin_id, "member": user_id})
    return name


@dataclass
class JoinDecision:
    chat_id: int
    approved: bool
    name: str


def decide_join(session: Session, admin_id: int, chat_id: int, approved: bool) -> JoinDecision:
    request = signup_control.get_request(session, chat_id)
    if request is None or request.status != signup_control.STATUS_PENDING:
        raise ActionError("הבקשה כבר טופלה.")
    if approved and signup_control.is_full(session):
        raise ActionError(f"אין מקום: הגעת ל־{settings.max_users} משתמשים.")
    signup_control.decide(session, chat_id, approved)
    audit.record(
        session, audit.ADMIN_APPROVE if approved else audit.ADMIN_REJECT,
        detail={"by": admin_id, "telegram_request": request.id},
    )
    return JoinDecision(chat_id, approved, request.display_name or "בלי שם")


def decide_web(session: Session, admin_id: int, signup_id: int, approved: bool) -> web_auth.Decision:
    decision = web_auth.decide_signup(session, signup_id, approved)
    if decision is None:
        raise ActionError("הבקשה כבר טופלה.")
    if decision.full:
        raise ActionError(f"אין מקום: הגעת ל־{settings.max_users} משתמשים. הבקשה נשארת ממתינה.")
    audit.record(
        session, audit.ADMIN_APPROVE if approved else audit.ADMIN_REJECT,
        user_id=decision.signup.user_id, detail={"by": admin_id, "web_signup": signup_id},
    )
    return decision
