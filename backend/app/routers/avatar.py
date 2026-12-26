"""
The profile circle, on the website and in the Mini App.
  GET /api/avatar    {photo: data URL or null, initials: str or null}
  PUT /api/avatar    change either; only the keys sent change
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.clean_input import require_clean_input
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.routers.miniapp import get_miniapp_user_id
from app.services import avatar, rate_limit

router = APIRouter(prefix="/api/avatar", tags=["avatar"], dependencies=[Depends(require_same_site), Depends(require_clean_input)])

CHANGES_PER_HOUR = 30


class AvatarUpdate(BaseModel):
    photo: Optional[str] = Field(default=None, max_length=avatar.MAX_BYTES * 4 // 3 + 8)
    initials: Optional[str] = Field(default=None, max_length=8)


@router.get("")
def get_avatar(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return avatar.read(session, user_id)


@router.put("")
def put_avatar(
    body: AvatarUpdate, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> dict:
    if not rate_limit.hit(f"avatar:{user_id}", CHANGES_PER_HOUR, window_seconds=3600):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי שינויים. אפשר לנסות שוב בעוד שעה.")
    try:
        return avatar.save(session, user_id, body.model_dump(exclude_unset=True))
    except avatar.AvatarError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
