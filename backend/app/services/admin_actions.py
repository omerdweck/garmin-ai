"""
What the owner can do from the dashboard, run by the worker (tasks.admin_*).

The same actions as /admin in the bot - change a monthly limit, block, delete,
approve or reject a join request - with two differences: every one is
written to the security log with the admin who did it, and deleting needs
the member's name typed back, since a tap is easier to misplace than a typed
command. An admin can't be blocked or deleted from here: losing the only
admin would lock the dashboard with no way back in.

Every task that takes an admin_id checks it again (require_admin). The page's
request was checked when it was queued; by the time it runs the flag may be
gone, and a task that trusted its arguments would act for anybody.
"""

from dataclasses import dataclass
from typing import Optional

from sqlmodel import Session, select

from app.core.config import settings
from app.models.user import User
from app.services import audit, signup_control, web_auth
from app.services.account_lifecycle import delete_user_completely
from app.services.feedback import who
from app.services.usage_limits import MAX_LIMIT_USD


class ActionError(ValueError):
    """A message for the owner: shown as is."""


def require_admin(session: Session, admin_id: int) -> None:
    """ActionError unless this is, right now, an active admin."""
    row = session.exec(select(User.is_admin, User.is_active).where(User.id == admin_id)).first()
    if row is None or not (row.is_admin and row.is_active):
        audit.record(session, audit.ADMIN_DENIED, user_id=admin_id if row else None, detail={"via": "worker"})
        raise ActionError("הפעולה הזו פתוחה רק למנהל.")


def set_limit(session: Session, admin_id: int, user_id: int, limit: Optional[float]) -> User:
    """The monthly ceiling in USD. limit=None goes back to the default; 0 blocks the coach (the data stays)."""
    require_admin(session, admin_id)
    if limit is not None and not 0 <= limit <= MAX_LIMIT_USD:
        raise ActionError(f"מכסה חודשית בין 0 ל־{MAX_LIMIT_USD:g} דולר.")
    user = session.get(User, user_id)
    if user is None:
        raise ActionError("המשתמש לא נמצא.")
    if limit == 0 and user.is_admin:
        raise ActionError("אי אפשר לחסום מנהל.")
    before = user.monthly_cost_limit_usd
    user.monthly_cost_limit_usd = limit
    session.add(user)
    session.commit()
    audit.record(
        session, audit.ADMIN_LIMIT, user_id=user.id,
        detail={"by": admin_id, "from_usd": before, "to_usd": limit, "default_usd": settings.member_monthly_limit_usd},
    )
    return user


def delete_member(session: Session, admin_id: int, user_id: int, confirm: str) -> str:
    require_admin(session, admin_id)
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
    require_admin(session, admin_id)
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
    require_admin(session, admin_id)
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
