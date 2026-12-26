"""
POST /api/feedback: a member's bug report or idea, from the website.

The worker writes it (tasks.submit_feedback_task): the web roles get nothing
on the feedback table, and telling the owner's phone needs the admins' push
addresses, which this process can't read either. The daily limit is checked
there too, in services/feedback.submit.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.core.clean_input import require_clean_input
from app.core.web_cookies import require_same_site
from app.models.feedback import MAX_TEXT
from app.routers.chat import JobResponse, _start
from app.routers.miniapp import get_miniapp_user_id
from app.services import rate_limit

router = APIRouter(prefix="/api/feedback", tags=["feedback"], dependencies=[Depends(require_same_site), Depends(require_clean_input)])


class FeedbackRequest(BaseModel):
    category: Literal["bug", "idea", "other"]
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    context: Optional[str] = Field(default=None, max_length=32, pattern=r"^[a-z_-]*$")


@router.post("", response_model=JobResponse)
def send_feedback(body: FeedbackRequest, user_id: int = Depends(get_miniapp_user_id)) -> JobResponse:
    # A burst guard in front of the worker; the real limit (a day) is in the task.
    if not rate_limit.hit(f"feedback-burst:{user_id}", 10, window_seconds=10 * 60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד רגע.")
    return JobResponse(job=_start(user_id, "app.tasks.submit_feedback_task", [user_id, body.category, body.text, body.context]))
