"""
The Connect IQ watch app's API.

From the watch, `Authorization: Bearer <its secret>` after pairing:
  POST /api/watch/pair/start    a new secret and the six digits to show
  POST /api/watch/pair/state    has the member typed the digits yet?
  GET  /api/watch/home          everything the home screen and glance show
  POST /api/watch/morning       is last night in, and is it worth an alert?
  POST /api/watch/food          log a meal
  POST /api/watch/undo          remove an entry
  POST /api/watch/ease          today's workout, easier
  POST /api/watch/ask           a question for the coach              -> {job}
  POST /api/watch/voice         a recording, into text                -> {job}
  GET  /api/watch/job/{job}     waits a few seconds for the answer

From the website or the Mini App, with the member's own login:
  POST /api/watch/confirm, GET /api/watch/devices, POST /api/watch/devices/{id}/remove

Two things here are shaped by the watch's battery, where every exchange with
the phone wakes the radio: answers are small and complete, so a screen needs
one request; and the server holds a request open for a few seconds rather
than have the watch ask again and again.
"""

import asyncio
import logging
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core import clock
from app.core.config import settings
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.models.user import User
from app.models.watch_device import WatchDevice
from app.routers import chat
from app.routers.miniapp import get_miniapp_user_id
from app.services import activity as activity_counter
from app.services import app_sync, calorie_tracking, rate_limit, watch, watch_brief, watch_voice

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/watch", tags=["watch"])
_bearer = HTTPBearer(auto_error=False)

# Phones and proxies give up on a silent request; this stays well inside.
HOLD_SECONDS = 8
MORNING_HOURS = range(3, 13)


def _limit(key: str, limit: int, window: int = rate_limit.WINDOW_SECONDS) -> None:
    if not rate_limit.hit(f"watch:{key}", limit, window_seconds=window):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many requests")


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def current_watch(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    session: Session = Depends(get_session),
) -> WatchDevice:
    device = watch.find(session, credentials.credentials) if credentials is not None else None
    if device is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unknown watch")
    if not session.exec(select(User.is_active).where(User.id == device.user_id)).first():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not an active user")
    _limit(f"use:{device.id}", 60, window=60)
    watch.touch(session, device)
    activity_counter.record_user(device.user_id, "watch")
    return device


# --- pairing ---------------------------------------------------------------------


class PairStart(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)


@router.post("/pair/start")
def pair_start(body: PairStart, request: Request) -> dict:
    _limit(f"pair:{_ip(request)}", 20)
    try:
        return watch.start_pairing(body.name)
    except watch.PairingError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


class PairState(BaseModel):
    token: str = Field(min_length=20, max_length=100)


@router.post("/pair/state")
def pair_state(body: PairState, request: Request, session: Session = Depends(get_session)) -> dict:
    _limit(f"pair-state:{_ip(request)}", 400)
    return {"state": watch.pairing_state(session, body.token)}


class Confirm(BaseModel):
    code: str = Field(max_length=12)


@router.post("/confirm", dependencies=[Depends(require_same_site)])
def confirm(
    body: Confirm, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> dict:
    if not rate_limit.hit(f"watch:confirm:{user_id}", 10):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי ניסיונות. אפשר לנסות שוב בעוד רבע שעה.")
    try:
        return watch.confirm(session, user_id, body.code)
    except watch.PairingError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/devices")
def devices(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return {"devices": watch.devices(session, user_id)}


@router.post("/devices/{device_id}/remove", dependencies=[Depends(require_same_site)])
def remove(
    device_id: int, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> dict:
    if not watch.revoke(session, user_id, device_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="השעון הזה כבר לא מחובר.")
    return {"devices": watch.devices(session, user_id)}


# --- reading -----------------------------------------------------------------------


def _home(session: Session, user_id: int) -> dict:
    brief = watch_brief.home(session, user_id)
    if not brief["night"] and clock.now_local().hour in MORNING_HOURS:
        # Opened before last night arrived: fetch it now rather than at the
        # next scheduled sync. request_sync limits itself.
        brief["sync"] = app_sync.request_sync(session, user_id)
    return brief


@router.get("/home")
def home(device: WatchDevice = Depends(current_watch), session: Session = Depends(get_session)) -> dict:
    return _home(session, device.user_id)


@router.post("/morning")
def morning(device: WatchDevice = Depends(current_watch), session: Session = Depends(get_session)) -> dict:
    """`wait`: last night is not here yet, ask again in a while. Otherwise the day's brief, alert included."""
    device_id, user_id = device.id, device.user_id
    brief = _home(session, user_id)
    watch.mark_morning(session, device_id, alerted=bool(brief["night"] and brief["alert"]))
    return {"wait": not brief["night"], "home": brief}


# --- changing ------------------------------------------------------------------------


async def _held(job_id: str, user_id: int) -> dict:
    """The job's answer, waiting for it a little: {state: done, result} or {state: pending, job}."""
    deadline = time.monotonic() + HOLD_SECONDS
    while True:
        answer = await run_in_threadpool(chat.job, job_id, user_id)
        if answer["state"] == "done" or time.monotonic() >= deadline:
            return answer if answer["state"] == "done" else {"state": "pending", "job": job_id}
        await asyncio.sleep(0.4)


async def _act(device: WatchDevice, action: str, params: dict) -> dict:
    user_id = device.user_id
    job_id = await run_in_threadpool(chat._start, user_id, "app.tasks.watch_action_task", [user_id, action, params])
    return await _held(job_id, user_id)


async def _act_on_food(device: WatchDevice, session: Session, action: str, params: dict) -> dict:
    user_id = device.user_id
    answer = await _act(device, action, params)
    if answer["state"] == "done":
        # The new total travels with the answer, so the screen needs no second request.
        answer["cal"] = await run_in_threadpool(watch_brief.calories, session, user_id)
    return answer


class Food(BaseModel):
    kcal: int = Field(ge=calorie_tracking.MIN_CALORIES, le=calorie_tracking.MAX_ENTRY_CALORIES)
    # Made by the watch, so sending again after a lost answer logs nothing twice.
    id: str = Field(min_length=8, max_length=40, pattern=r"^[A-Za-z0-9\-]+$")
    date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.post("/food")
async def food(
    body: Food, device: WatchDevice = Depends(current_watch), session: Session = Depends(get_session)
) -> dict:
    return await _act_on_food(device, session, "food", body.model_dump())


class Undo(BaseModel):
    entry: int = Field(ge=1)


@router.post("/undo")
async def undo(
    body: Undo, device: WatchDevice = Depends(current_watch), session: Session = Depends(get_session)
) -> dict:
    return await _act_on_food(device, session, "undo", body.model_dump())


class Ease(BaseModel):
    workout: int = Field(ge=1)


@router.post("/ease")
async def ease(body: Ease, device: WatchDevice = Depends(current_watch)) -> dict:
    return await _act(device, "ease", body.model_dump())


class Ask(BaseModel):
    text: str = Field(min_length=1, max_length=500)


@router.post("/ask")
def ask(body: Ask, device: WatchDevice = Depends(current_watch)) -> dict:
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty question")
    # The website's own budget, so a watch doesn't double what one member can queue.
    if not rate_limit.hit(f"chat:send:{device.user_id}", chat.SENDS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many messages")
    return {"state": "pending", "job": chat._start(device.user_id, "app.tasks.watch_coach_turn_task", [device.user_id, text])}


@router.post("/voice")
async def voice(request: Request, mode: Literal["ask", "food"] = "ask", device: WatchDevice = Depends(current_watch)) -> dict:
    if not settings.is_transcription_configured:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="voice is off")
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type not in watch_voice.TYPES:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="wav or ogg only")
    user_id = device.user_id
    await run_in_threadpool(_limit, f"voice:{user_id}", 6, 60)
    audio = bytearray()
    async for chunk in request.stream():
        audio += chunk
        if len(audio) > watch_voice.MAX_BYTES:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="recording too long")
    if not audio:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty recording")
    key = await run_in_threadpool(watch_voice.store, bytes(audio))
    job_id = await run_in_threadpool(chat._start, user_id, "app.tasks.watch_voice_task", [user_id, key, content_type, mode])
    return {"state": "pending", "job": job_id}


@router.get("/job/{job_id}")
async def job(job_id: str, device: WatchDevice = Depends(current_watch)) -> dict:
    return await _held(job_id, device.user_id)
