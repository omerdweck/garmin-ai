"""
The owner's dashboard: reports on every member, so admins only.

Who is admin is read from the database on every request (user.is_admin,
set by migration for ADMIN_CHAT_ID), never from the token: taking the
flag away ends access at once. A member who is not admin gets 403, the
same answer whether or not the route exists for them.

The reports read all members' rows, which this process is not allowed to
do. They are built by the worker (tasks.admin_report_task) and kept a
minute in Redis, so looking around the dashboard costs one query set per
minute at most.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.user import User
from app.routers.miniapp import get_miniapp_user_id
from app.models.feedback import MAX_TEXT
from app.services import admin_reports, audit, rate_limit
from app.services.usage_limits import MAX_LIMIT_USD

router = APIRouter(prefix="/api/admin", tags=["admin"])


# The page shows no way here to anyone else, so a refusal is worth a line in
# the security log - but not a line per request from a script in a loop.
DENIED_LOGGED_PER_HOUR = 20


def require_admin(
    request: Request, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> int:
    if not session.exec(select(User.is_admin).where(User.id == user_id)).first():
        if rate_limit.hit(f"admin-denied:{user_id}", DENIED_LOGGED_PER_HOUR, window_seconds=3600):
            ip = request.client.host if request.client else None
            audit.record(session, audit.ADMIN_DENIED, user_id=user_id, ip=ip, detail={"path": request.url.path[:80]})
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admins only")
    return user_id


@router.get("/report")
def report(
    section: str = Query(pattern="^(" + "|".join(admin_reports.SECTIONS) + ")$"),
    days: int = Query(30),
    admin_id: int = Depends(require_admin),
) -> dict:
    if days not in admin_reports.RANGES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="days must be 7, 30 or 90")
    ready = admin_reports.cached(section, days)
    if ready is not None:
        return {"report": ready}
    if not rate_limit.hit(f"admin-report:{admin_id}", 120, window_seconds=10 * 60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד רגע.")
    from app.routers.chat import _start  # the shared job owner check and polling

    return {"job": _start(admin_id, "app.tasks.admin_report_task", [admin_id, section, days])}


def _write(admin_id: int, task: str, args: list) -> dict:
    """Every admin write: rate-limited, then done by the worker (this process can't touch other members' rows)."""
    if not rate_limit.hit(f"admin-write:{admin_id}", 60, window_seconds=10 * 60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד רגע.")
    from app.routers.chat import _start

    return {"job": _start(admin_id, task, args)}


@router.get("/member/{member_id}")
def member(member_id: int, days: int = Query(30), admin_id: int = Depends(require_admin)) -> dict:
    """One member's page: their activity, tokens by kind, sync state and security log."""
    if days not in admin_reports.RANGES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="days must be 7, 30 or 90")
    section = f"member-{member_id}"
    ready = admin_reports.cached(section, days)
    if ready is not None:
        return {"report": ready}
    if not rate_limit.hit(f"admin-report:{admin_id}", 120, window_seconds=10 * 60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד רגע.")
    from app.routers.chat import _start

    return {"job": _start(admin_id, "app.tasks.admin_report_task", [admin_id, section, days])}


@router.post("/incidents/{incident_id}/ack")
def acknowledge_incident(incident_id: int, admin_id: int = Depends(require_admin)) -> dict:
    """Stop the reminders for one open incident."""
    return _write(admin_id, "app.tasks.acknowledge_incident_task", [admin_id, incident_id])


class StatusRequest(BaseModel):
    status: Literal["new", "read", "done"]


class ReplyRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)


@router.post("/feedback/{feedback_id}/status")
def feedback_status(feedback_id: int, body: StatusRequest, admin_id: int = Depends(require_admin)) -> dict:
    return _write(admin_id, "app.tasks.feedback_status_task", [admin_id, feedback_id, body.status])


@router.post("/feedback/{feedback_id}/reply")
def feedback_reply(feedback_id: int, body: ReplyRequest, admin_id: int = Depends(require_admin)) -> dict:
    return _write(admin_id, "app.tasks.feedback_reply_task", [admin_id, feedback_id, body.text])


class LimitRequest(BaseModel):
    # USD a month. None: back to the default. 0: blocked from the coach.
    # Required, so a page left open from when this was a message count is refused.
    usd: Optional[float] = Field(ge=0, le=MAX_LIMIT_USD)


class DeleteRequest(BaseModel):
    confirm: str = Field(min_length=1, max_length=200)


class DecisionRequest(BaseModel):
    approve: bool


@router.post("/users/{member_id}/limit")
def set_limit(member_id: int, body: LimitRequest, admin_id: int = Depends(require_admin)) -> dict:
    return _write(admin_id, "app.tasks.admin_set_limit_task", [admin_id, member_id, body.usd])


@router.post("/users/{member_id}/delete")
def delete_member(member_id: int, body: DeleteRequest, admin_id: int = Depends(require_admin)) -> dict:
    return _write(admin_id, "app.tasks.admin_delete_user_task", [admin_id, member_id, body.confirm])


@router.post("/requests/telegram/{chat_id}")
def decide_telegram(chat_id: int, body: DecisionRequest, admin_id: int = Depends(require_admin)) -> dict:
    return _write(admin_id, "app.tasks.admin_join_decision_task", [admin_id, chat_id, body.approve])


@router.post("/requests/web/{signup_id}")
def decide_web(signup_id: int, body: DecisionRequest, admin_id: int = Depends(require_admin)) -> dict:
    return _write(admin_id, "app.tasks.admin_signup_decision_task", [admin_id, signup_id, body.approve])
