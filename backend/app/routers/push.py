"""
Turning phone notifications on and off, for the installed website.

  GET  /api/push/key          this server's public VAPID key (null: push is off)
  POST /api/push/subscribe    remember this browser for the logged-in user
  POST /api/push/unsubscribe  forget it

Only the website calls these; the Mini App's notifications are Telegram's.
"""

from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.clean_input import require_clean_input
from app.core.config import settings
from app.core.web_cookies import require_same_site
from app.db.session import get_session
from app.routers.miniapp import get_miniapp_user_id
from app.services import push

router = APIRouter(prefix="/api/push", tags=["push"], dependencies=[Depends(require_same_site), Depends(require_clean_input)])

# The worker sends an HTTP request to whatever address is stored here, so
# only the real push services are accepted - otherwise a member could point
# our server at any address they like (an internal one included).
PUSH_HOSTS = (
    "fcm.googleapis.com",                # Chrome, Edge on Android, Samsung Internet
    "updates.push.services.mozilla.com", # Firefox
    ".push.apple.com",                   # Safari, iPhone home-screen apps
    ".notify.windows.com",               # Edge on Windows
)


def allowed_endpoint(endpoint: str) -> bool:
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:  # a broken [address], or a port that is no port
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password:
        return False
    return any(host == h.lstrip(".") or (h.startswith(".") and host.endswith(h)) for h in PUSH_HOSTS)


class KeyResponse(BaseModel):
    public_key: Optional[str]


class SubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=20, max_length=200)
    auth: str = Field(min_length=8, max_length=100)


class SubscribeRequest(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: SubscriptionKeys


class UnsubscribeRequest(BaseModel):
    endpoint: str = Field(max_length=1000)


@router.get("/key")
def key() -> KeyResponse:
    return KeyResponse(public_key=settings.vapid_public_key if push.enabled() else None)


@router.post("/subscribe", status_code=status.HTTP_204_NO_CONTENT)
def subscribe(
    body: SubscribeRequest,
    request: Request,
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> None:
    if not push.enabled():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="push is off")
    if not allowed_endpoint(body.endpoint):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="not a push service")
    push.subscribe(session, user_id, body.endpoint, body.keys.p256dh, body.keys.auth,
                   request.headers.get("user-agent"))


@router.post("/unsubscribe", status_code=status.HTTP_204_NO_CONTENT)
def unsubscribe(
    body: UnsubscribeRequest,
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> None:
    push.unsubscribe(session, user_id, body.endpoint)
