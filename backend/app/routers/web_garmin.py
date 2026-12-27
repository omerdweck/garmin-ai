"""
Connecting Garmin from the website.

The website logs in to Garmin itself - the password goes from the browser
to this request and on to Garmin, and is never written or queued - then
hands the token to the worker sealed with a public key
(services/garmin_handoff.py). This process can't read any stored token,
including the one it just handed over.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.celery_app import celery_app
from app.core.garmin_client import GarminAuthError, GarminRateLimitError, login_to_garmin
from app.core.web_cookies import require_same_site
from app.db.session import get_session, release_place
from app.routers.miniapp import get_miniapp_user_id
from app.services import garmin_handoff, rate_limit
from app.services.garmin_throttle import is_throttled, mark_throttled

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/garmin", tags=["web-garmin"], dependencies=[Depends(require_same_site)])

# Each attempt is a real login against Garmin, and Garmin blocks the
# server's address when it sees too many - which would cut off every
# member's sync, not only this one. So: few per member, few per address.
ATTEMPTS_PER_USER = 5
ATTEMPTS_PER_IP = 10
WINDOW_SECONDS = 15 * 60

WRONG_DETAILS = "פרטי ההתחברות לגרמין שגויים. בדוק את המייל והסיסמה ונסה שוב."
GARMIN_BUSY = "גרמין חוסמים כרגע ניסיונות התחברות (הגבלה זמנית מצדם). נסה שוב בעוד כמה דקות."
TOO_MANY = "יותר מדי ניסיונות. נסה שוב בעוד רבע שעה."
NOT_AVAILABLE = "חיבור Garmin מהאתר לא זמין כרגע. אפשר להתחבר דרך הבוט בטלגרם."
FAILED = "החיבור לגרמין נכשל. נסה שוב בעוד כמה דקות."


class ConnectRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)
    summary_hour: Optional[int] = Field(default=None, ge=0, le=23)


def _refuse(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


@router.post("/connect", status_code=status.HTTP_202_ACCEPTED)
def connect(
    body: ConnectRequest,
    request: Request,
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> dict:
    if not garmin_handoff.is_configured():
        raise _refuse(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_AVAILABLE)
    ip = rate_limit.network(request.client.host) if request.client else "unknown"
    if not rate_limit.hit(f"garmin_connect:user:{user_id}", ATTEMPTS_PER_USER, window_seconds=WINDOW_SECONDS):
        raise _refuse(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY)
    if not rate_limit.hit(f"garmin_connect:ip:{ip}", ATTEMPTS_PER_IP, window_seconds=WINDOW_SECONDS):
        raise _refuse(status.HTTP_429_TOO_MANY_REQUESTS, TOO_MANY)
    if is_throttled():
        raise _refuse(status.HTTP_429_TOO_MANY_REQUESTS, GARMIN_BUSY)

    # Garmin can take many seconds. The login check above borrowed a database
    # connection; give it back now, or a few people connecting at once hold
    # all of them and the site stops. The session borrows again when needed.
    session.close()
    release_place(request)
    try:
        # Same normalising as the bot: phone keyboards capitalise the first letter.
        token_bundle = login_to_garmin(body.email.strip().lower(), body.password)
    except GarminAuthError:
        raise _refuse(status.HTTP_400_BAD_REQUEST, WRONG_DETAILS)
    except GarminRateLimitError:
        mark_throttled()
        raise _refuse(status.HTTP_429_TOO_MANY_REQUESTS, GARMIN_BUSY)
    except Exception:
        # Never log the request body: it carries the password.
        logger.exception("Garmin login from the website failed for user %s", user_id)
        raise _refuse(status.HTTP_502_BAD_GATEWAY, FAILED)

    garmin_handoff.hand_off(session, user_id, token_bundle, body.summary_hour)
    celery_app.send_task("app.tasks.adopt_garmin_handoff_task", args=[user_id])
    return {"status": "connecting"}
