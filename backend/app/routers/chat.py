"""
The coach chat on the website.

  GET  /api/chat/history        the conversation, Telegram's part included
  GET  /api/chat/cards          proposals still waiting for an answer
  POST /api/chat/send           a question for the coach      -> {job}
  POST /api/chat/card           a card's button               -> {job}
  GET  /api/chat/job/{job}      {state: "pending"} or {state: "done", result}

Asking and acting are queued to the worker, which holds the Anthropic key and
the Garmin tokens; this public process holds neither (see services/web_chat).
A job id is only answered to the member who started it: the id is recorded
against them in Redis, so a guessed or leaked id reads nothing.
"""

import logging
import uuid
from typing import Literal, Optional

from celery.result import AsyncResult
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.celery_app import celery_app
from app.core.config import settings
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.routers.miniapp import get_miniapp_user_id
from app.services import rate_limit, web_chat
from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"], dependencies=[Depends(require_same_site)])

# Who started a job, for as long as anyone could still be waiting on it.
JOB_TTL_SECONDS = 60 * 60
# Beyond the daily quota (counted in the worker): how fast one member can
# fill the queue. Generous for a person typing, a wall for a script.
SENDS_PER_MINUTE = 6
CARD_ACTIONS_PER_MINUTE = 20


def _job_key(job_id: str) -> str:
    return f"webchat:job:{job_id}"


def _start(user_id: int, task: str, args: list) -> str:
    job_id = str(uuid.uuid4())
    try:
        _redis().set(_job_key(job_id), user_id, ex=JOB_TTL_SECONDS)
    except Exception:
        logger.exception("Could not record chat job owner")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="try again shortly")
    celery_app.send_task(task, args=args, task_id=job_id)
    return job_id


class JobResponse(BaseModel):
    job: str


class SendRequest(BaseModel):
    text: str = Field(min_length=1, max_length=web_chat.MAX_QUESTION_CHARS)


class CardRequest(BaseModel):
    action: Literal[
        "plan_approve", "plan_discard",
        "workout_save", "workout_send", "workout_discard",
        "week_all", "week_keep", "week_drop",
    ]
    workout_id: Optional[int] = Field(default=None, ge=1)
    day: Optional[str] = Field(default=None, max_length=10)
    proposal_id: Optional[str] = Field(default=None, max_length=32)


@router.get("/history")
def history(
    before: Optional[int] = Query(default=None, ge=1),
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> dict:
    return web_chat.history(session, user_id, before_id=before)


@router.get("/cards")
def cards(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return {"cards": web_chat.pending_cards(session, user_id)}


@router.post("/send", response_model=JobResponse)
def send(body: SendRequest, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty message")
    if not settings.is_claude_configured:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="coach not configured")
    if not rate_limit.hit(f"chat:send:{user_id}", SENDS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many messages")
    return JobResponse(job=_start(user_id, "app.tasks.web_coach_turn_task", [user_id, text]))


@router.post("/card", response_model=JobResponse)
def card(body: CardRequest, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    if not rate_limit.hit(f"chat:card:{user_id}", CARD_ACTIONS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many actions")
    return JobResponse(
        job=_start(
            user_id,
            "app.tasks.web_card_action_task",
            [user_id, body.action, body.workout_id, body.day, body.proposal_id],
        )
    )


@router.get("/job/{job_id}")
def job(job_id: str, user_id: int = Depends(get_miniapp_user_id)) -> dict:
    try:
        uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such job")
    owner = _redis().get(_job_key(job_id))
    if owner is None or int(owner) != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such job")
    result = AsyncResult(job_id, app=celery_app)
    if result.successful():
        return {"state": "done", "result": result.result}
    if result.failed():
        # The tasks turn every expected failure into a result; this is a crash
        # or a time limit, and the member only needs to know to try again.
        return {"state": "done", "result": {"ok": False, "message": "משהו השתבש אצלי 😕 נסה שוב בעוד רגע."}}
    return {"state": "pending"}
