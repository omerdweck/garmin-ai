"""
The coach chat on the website.

  GET  /api/chat/history        the conversation, Telegram's part included
  GET  /api/chat/cards          proposals still waiting for an answer
  POST /api/chat/send           a question for the coach      -> {job}
  POST /api/chat/card           a card's button               -> {job}
  GET  /api/chat/builder        the workout builder's choices
  POST /api/chat/build          build a workout with the coach -> {job}
  GET  /api/chat/job/{job}      {state: "pending", text} or {state: "done", result};
                                text is the answer so far, while it is written

Asking and acting are queued to the worker, which holds the Anthropic key and
the Garmin tokens; this public process holds neither (see services/web_chat).
A job id is only answered to the member who started it: the id is recorded
against them in Redis, so a guessed or leaked id reads nothing.
"""

import logging
import uuid
from datetime import date, timedelta
from typing import Literal, Optional

from celery.result import AsyncResult
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.celery_app import celery_app
from app.core import clock
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.routers.miniapp import get_miniapp_user_id
from app.services import live_answer, rate_limit, web_chat, workout_builder
from app.services.sync_lock import _redis
from app.services.workout_view import SPORT_LABELS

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
        "program_approve", "program_discard", "review_accept", "review_keep",
    ]
    workout_id: Optional[int] = Field(default=None, ge=1)
    day: Optional[str] = Field(default=None, max_length=10)
    proposal_id: Optional[str] = Field(default=None, max_length=32)


@router.get("/history")
def history(
    before: Optional[int] = Query(default=None, ge=1),
    after: Optional[int] = Query(default=None, ge=0),
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> dict:
    return web_chat.history(session, user_id, before_id=before, after_id=after)


@router.get("/cards")
def cards(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return {"cards": web_chat.pending_cards(session, user_id)}


@router.post("/send", response_model=JobResponse)
def send(body: SendRequest, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty message")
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
    return {"state": "pending", "text": live_answer.read(job_id)}


# --- the workout builder ------------------------------------------------------
# The same steps as the bot's "🏋️ אימון חדש עם המאמן": sport, by time or
# distance, how much, focus, optionally a day. The answer is the coach's
# ordinary reply in the shared chat, with the built workout as a card.

BUILDER_DAYS_AHEAD = 14


class BuildRequest(BaseModel):
    sport: str = Field(max_length=20)
    mode: Literal["t", "d"]
    amount: int = Field(ge=1, le=300_000)
    focus: str = Field(max_length=20)
    day: Optional[str] = Field(default=None, max_length=10)


@router.get("/builder")
def builder(user_id: int = Depends(get_miniapp_user_id)) -> dict:
    today = clock.today()
    return {
        "sports": [
            {
                "key": s,
                "emoji": SPORT_LABELS[s][0],
                "label": SPORT_LABELS[s][1],
                "focus": [{"key": k, "label": v} for k, v in workout_builder.FOCUS[s].items()],
                "distance": (
                    {"min": workout_builder.DISTANCE_RANGE_METRES[s][0], "max": workout_builder.DISTANCE_RANGE_METRES[s][1]}
                    if s in workout_builder.DISTANCE_SPORTS else None
                ),
            }
            for s in workout_builder.BUILDER_SPORTS
        ],
        "durations": workout_builder.DURATIONS,
        "minutes": {"min": workout_builder.TIME_RANGE_MINUTES[0], "max": workout_builder.TIME_RANGE_MINUTES[1]},
        "days": web_chat.day_choices(today, BUILDER_DAYS_AHEAD),
    }


@router.post("/build", response_model=JobResponse)
def build(body: BuildRequest, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    if body.sport not in workout_builder.FOCUS or body.focus not in workout_builder.FOCUS[body.sport]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="unknown sport or focus")
    if body.mode == "d" and body.sport not in workout_builder.DISTANCE_SPORTS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="no distance for this sport")
    if not workout_builder.valid_amount(body.sport, body.mode, body.amount):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="amount out of range")
    day = None
    if body.day:
        try:
            day = date.fromisoformat(body.day)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="bad day")
        today = clock.today()
        if not today <= day <= today + timedelta(days=BUILDER_DAYS_AHEAD - 1):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="day out of range")
    # The same budget as a typed question: a built workout is a coach turn.
    if not rate_limit.hit(f"chat:send:{user_id}", SENDS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many messages")
    text = workout_builder.builder_request(body.sport, body.mode, body.amount, body.focus, day)
    return JobResponse(job=_start(user_id, "app.tasks.web_coach_turn_task", [user_id, text]))
