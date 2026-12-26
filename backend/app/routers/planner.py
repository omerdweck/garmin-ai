"""
The website's training week, calorie tracking and manual workouts.

  GET  /api/schedule?offset=N    the week (Sunday-Saturday), N weeks from this one
  GET  /api/workouts/{id}        one proposed or scheduled workout, for its sheet and editor
  GET  /api/exercises?q=         strength exercises Garmin knows
  GET  /api/calories             today's balance and the tracking settings
  GET  /api/manual               the choices and the last workouts entered by hand
  POST /api/planner/action       any change                               -> {job}

Reading runs here as web_rw. Every change is queued to the worker (see
services/web_planner.act) and read back through GET /api/chat/job/{job}.
"""

import json
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session

from app.core.clean_input import require_clean_input
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.routers.chat import JobResponse, _start
from app.routers.miniapp import get_miniapp_user_id
from app.services import goal_race, rate_limit, web_planner
from app.services.workout_schema import search_exercises

router = APIRouter(tags=["planner"], dependencies=[Depends(require_same_site), Depends(require_clean_input)])

ACTIONS_PER_MINUTE = 30
MAX_SPEC_CHARS = 40_000

Action = Literal[
    "workout_move", "workout_send", "workout_delete", "workout_edit", "workout_file",
    "cal_target", "cal_add", "cal_delete", "cal_burn", "cal_burn_average", "cal_reminders",
    "manual_add", "manual_delete",
    "race_save", "race_delete",
]


class PlannerAction(BaseModel):
    action: Action
    workout_id: Optional[int] = Field(default=None, ge=1)
    entry_id: Optional[int] = Field(default=None, ge=1)
    activity_id: Optional[int] = Field(default=None, ge=1)
    date: Optional[str] = Field(default=None, max_length=10)
    calories: Optional[int] = Field(default=None, ge=0, le=100_000)
    hours: Optional[list[int]] = Field(default=None, max_length=3)
    type: Optional[str] = Field(default=None, max_length=40)
    day_offset: Optional[int] = Field(default=None, ge=0, le=web_planner.MANUAL_DAYS_BACK)
    minutes: Optional[int] = Field(default=None, ge=1, le=24 * 60)
    distance_m: Optional[float] = Field(default=None, gt=0, le=1_000_000)
    effort: Optional[int] = Field(default=None, ge=1, le=10)
    name: Optional[str] = Field(default=None, max_length=80)
    target_seconds: Optional[int] = Field(default=None, ge=60, le=goal_race.MAX_TARGET_SECONDS)
    format: Optional[Literal["fit", "zwo", "erg", "mrc"]] = None
    # An edited workout; its contents are checked by workout_schema in the worker.
    spec: Optional[dict] = None

    @field_validator("spec")
    @classmethod
    def _small(cls, spec):
        if spec is not None and len(json.dumps(spec)) > MAX_SPEC_CHARS:
            raise ValueError("too large")
        return spec


@router.get("/api/schedule")
def get_schedule(
    offset: int = Query(default=0, ge=web_planner.OLDEST_WEEK, le=web_planner.NEWEST_WEEK),
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> dict:
    return web_planner.schedule(session, user_id, offset)


@router.get("/api/workouts/{workout_id}")
def get_workout(
    workout_id: int, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> dict:
    detail = web_planner.workout_detail(session, user_id, workout_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such workout")
    return detail


@router.get("/api/exercises")
def exercises(q: str = Query(min_length=2, max_length=60), user_id: int = Depends(get_miniapp_user_id)) -> dict:
    return {"names": search_exercises(q)}


@router.get("/api/calories")
def get_calories(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return web_planner.calorie_day(session, user_id)


@router.get("/api/manual")
def get_manual(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return web_planner.manual_recent(session, user_id)


@router.post("/api/planner/action", response_model=JobResponse)
def planner_action(body: PlannerAction, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    if not rate_limit.hit(f"planner:action:{user_id}", ACTIONS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many actions")
    params = body.model_dump(exclude={"action"}, exclude_unset=True)
    return JobResponse(job=_start(user_id, "app.tasks.web_planner_task", [user_id, body.action, params]))
