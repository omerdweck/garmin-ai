"""
The website's settings page.
  GET  /api/settings             preferences, Garmin state, linked channels
  PUT  /api/settings             change preferences (only the keys sent)
  GET  /api/settings/profile     what the coach knows and remembers
  GET  /api/settings/usage       this month's quota, in tokens                  -> {job}
  POST /api/settings/action      delete a note, clear notes, pause/resume Garmin  -> {job}
  POST /api/settings/delete      delete the account (password re-checked)        -> {job}

Preferences are written here, as web_rw, which may touch only those columns.
Everything else is queued to the worker; the job is read back through
GET /api/chat/job/{job}, which answers only the member who started it.
"""

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.security import verify_password_or_dummy
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.models.user import User
from app.routers.chat import JobResponse, _start
from app.routers.miniapp import get_miniapp_user_id
from app.services import rate_limit, web_settings
from app.services.readiness import MAX_SLEEP_TARGET_MINUTES, MIN_SLEEP_TARGET_MINUTES

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_same_site)])

ACTIONS_PER_MINUTE = 20
DELETE_TRIES_PER_HOUR = 5


class SettingsUpdate(BaseModel):
    daily_summary_hour: Optional[int] = Field(default=None, ge=0, le=23)
    weekly_summary_day: Optional[int] = Field(default=None, ge=0, le=6)
    weekly_summary_hour: Optional[int] = Field(default=None, ge=0, le=23)
    # On or off, never null: the defaults are only "not sent" (see exclude_unset below).
    notify_post_workout: bool = True
    notify_anomalies: bool = True
    # Minutes; null resets to the default (8 hours).
    sleep_target_minutes: Optional[int] = Field(
        default=None, ge=MIN_SLEEP_TARGET_MINUTES, le=MAX_SLEEP_TARGET_MINUTES
    )

    # null: follow what Garmin says.
    gender_choice: Optional[Literal["male", "female", "none"]] = None


class ActionRequest(BaseModel):
    action: Literal["delete_note", "clear_notes", "pause_garmin", "resume_garmin"]
    note_id: Optional[int] = Field(default=None, ge=1)


class DeleteRequest(BaseModel):
    password: Optional[str] = Field(default=None, max_length=200)
    confirm: str = Field(max_length=20)


@router.get("")
def get_settings(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return web_settings.read(session, user_id)


@router.put("")
def put_settings(
    body: SettingsUpdate, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> dict:
    # exclude_unset: a key sent as null means "off", a key not sent means "leave it".
    return web_settings.save(session, user_id, body.model_dump(exclude_unset=True))


@router.get("/profile")
def get_profile(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return web_settings.profile(session, user_id)


@router.get("/usage", response_model=JobResponse)
def get_usage(user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    if not rate_limit.hit(f"settings:usage:{user_id}", ACTIONS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many requests")
    return JobResponse(job=_start(user_id, "app.tasks.member_usage_task", [user_id]))


@router.post("/action", response_model=JobResponse)
def action(body: ActionRequest, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    if body.action == "delete_note" and body.note_id is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="note_id required")
    if not rate_limit.hit(f"settings:action:{user_id}", ACTIONS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many actions")
    return JobResponse(job=_start(user_id, "app.tasks.web_account_task", [user_id, body.action, body.note_id]))


@router.post("/delete", response_model=JobResponse)
def delete_account(
    body: DeleteRequest, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> JobResponse:
    """
    Irreversible, so the member proves it's them once more: their website
    password if they have one, and in every case the word "מחק" typed out.
    """
    if not rate_limit.hit(f"settings:delete:{user_id}", DELETE_TRIES_PER_HOUR, window_seconds=3600):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many tries")
    if body.confirm.strip() != "מחק":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="confirm")
    hashed = session.exec(select(User.hashed_password).where(User.id == user_id)).first()
    if hashed is not None and not verify_password_or_dummy(body.password or "", hashed):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="password")
    logger.info("User %s asked to delete their account from the website", user_id)
    return JobResponse(job=_start(user_id, "app.tasks.web_account_task", [user_id, "delete_account", None]))
