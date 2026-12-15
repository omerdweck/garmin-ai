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

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.user import User
from app.routers.miniapp import get_miniapp_user_id
from app.services import admin_reports, rate_limit

router = APIRouter(prefix="/api/admin", tags=["admin"])


def require_admin(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> int:
    if not session.exec(select(User.is_admin).where(User.id == user_id)).first():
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

    return {"job": _start(admin_id, "app.tasks.admin_report_task", [section, days])}


@router.post("/incidents/{incident_id}/ack")
def acknowledge_incident(incident_id: int, admin_id: int = Depends(require_admin)) -> dict:
    """Stop the reminders for one open incident. The worker writes it: this process can't touch incidents."""
    if not rate_limit.hit(f"admin-write:{admin_id}", 60, window_seconds=10 * 60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד רגע.")
    from app.routers.chat import _start

    return {"job": _start(admin_id, "app.tasks.acknowledge_incident_task", [incident_id])}
