"""
The phone's lock screen widget.

  GET  /api/widget/data     the numbers, with `Authorization: Bearer <widget key>`

From the website or the Mini App, with the member's own login:
  GET  /api/widget/key      is there a working key, and when was it last used
  POST /api/widget/key      a new key, shown this once; replaces the old one
  POST /api/widget/key/revoke
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session, select

from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.models.user import User
from app.routers.miniapp import get_miniapp_user_id
from app.services import rate_limit, widget

router = APIRouter(prefix="/api/widget", tags=["widget"])
_bearer = HTTPBearer(auto_error=False)


def widget_user_id(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    session: Session = Depends(get_session),
) -> int:
    user_id = widget.user_for_key(session, credentials.credentials) if credentials is not None else None
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unknown widget key")
    if not session.exec(select(User.is_active).where(User.id == user_id)).first():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not an active user")
    if not rate_limit.hit(f"widget:{user_id}", 120):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many requests")
    # Not counted as activity: the phone asks by itself, nobody opened anything.
    return user_id


@router.get("/data")
def data(user_id: int = Depends(widget_user_id), session: Session = Depends(get_session)) -> dict:
    return widget.data(session, user_id)


@router.get("/key")
def key_status(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return widget.key_status(session, user_id)


@router.post("/key", dependencies=[Depends(require_same_site)])
def create_key(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    if not rate_limit.hit(f"widget-key:{user_id}", 10):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="יותר מדי ניסיונות. אפשר לנסות שוב בעוד רבע שעה.",
        )
    return {"key": widget.create_key(session, user_id)}


@router.post("/key/revoke", dependencies=[Depends(require_same_site)])
def revoke_key(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    widget.revoke_key(session, user_id)
    return widget.key_status(session, user_id)
