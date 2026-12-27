"""
The Mini App's API: what the dashboard page inside Telegram talks to.

Served by its own process (app/webapp.py), not by app/main.py, and under
/api only - Caddy forwards /api/* and nothing else, so the website's paused
/auth and /garmin routes are not reachable from the internet at all.

Two ways in, to the same endpoints:
  - Inside Telegram: POST /api/auth with Telegram's signed initData,
    verified against the bot token (app/core/telegram_webapp.py). A valid
    launch from an approved user gets a short-lived JWT, sent back as
    `Authorization: Bearer ...`.
  - In a browser: the website's session cookie, from /api/web/auth/login
    (app/routers/web_auth.py). Requests that change something must also
    carry the cross-site header (app/core/web_cookies.py).
Either way, every endpoint runs for that one user only.

Status codes, deliberately distinct:
  401 - we don't know it came from Telegram (forged, expired, other bot,
        bad or expired token). The page should ask Telegram again.
  403 - Telegram vouches for this person, but they aren't an approved user
        here (never joined, deleted their account, or not yet approved).
        The page shows "open the bot to connect" instead of an error.

Queries name their columns (select(User.id, ...)) instead of loading whole
rows: this process connects as a read-only role that may read only the
columns it needs from user and garmin_account (see the miniapp_readonly
migration), and a whole-row load would ask for the rest.
"""

from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlmodel import Session, select

from app.core import clock
from app.core.config import settings
from app.core.security import create_miniapp_token, decode_miniapp_token, decode_web_token
from app.core.web_cookies import ACCESS_COOKIE, require_same_site
from app.core.telegram_webapp import InitDataError, validate_init_data
from app.db.session import get_session
from app.models.garmin_account import GarminAccount
from app.models.history_import import HistoryImport
from app.models.user import User
from app.models.web_auth import WebSignup
from app.services import activity as activity_counter
from app.services import activity_page, app_sync, dashboard_stats, gender, health_day, muscles, notifications, rate_limit, web_auth, workout_stats

router = APIRouter(prefix="/api", tags=["miniapp"])

# For one member, over all their screens and devices. A screen opens with about
# ten requests and a waiting job asks about once a second, so ordinary use
# stays under a fifth of this; a script in a loop does not.
REQUESTS_PER_MINUTE = 600

# auto_error=False: a missing header should be our 401, not FastAPI's 403.
_bearer = HTTPBearer(auto_error=False)


class AuthRequest(BaseModel):
    init_data: str


class AuthResponse(BaseModel):
    token: str
    first_name: str
    garmin_linked: bool
    # 'male', 'female' or null: wording and pictures only.
    gender: Optional[str] = None


class MeResponse(BaseModel):
    user_id: int
    garmin_linked: bool


def _active_user_id(session: Session, telegram_id: int) -> Optional[int]:
    row = session.exec(
        select(User.id, User.is_active).where(User.telegram_chat_id == telegram_id)
    ).first()
    if row is None or not row.is_active:
        return None
    return row.id


def _garmin_linked(session: Session, user_id: int) -> bool:
    row = session.exec(
        select(GarminAccount.id, GarminAccount.disconnected_at).where(GarminAccount.user_id == user_id)
    ).first()
    return row is not None and row.disconnected_at is None


def get_miniapp_user_id(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    session: Session = Depends(get_session),
) -> int:
    """
    The dependency every data endpoint uses. Re-checks the user on each
    request rather than trusting the token alone: an account deleted while
    the page is open must stop answering immediately, not in an hour.

    A Bearer token means the Mini App; otherwise the website's cookie. The
    header wins when both are present, so a Mini App request is never
    judged by a cookie it didn't know it was sending.
    """
    if credentials is not None:
        user_id = decode_miniapp_token(credentials.credentials)
    else:
        user_id = _web_user_id(request, session)
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or expired token")
    # A single-column select returns the value itself: True, False or None.
    is_active = session.exec(select(User.is_active).where(User.id == user_id)).first()
    if not is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not an active user")
    if not rate_limit.hit(f"api:{user_id}", REQUESTS_PER_MINUTE, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד דקה.")
    activity_counter.record_user(user_id, "miniapp" if credentials is not None else "web")
    return user_id


def _web_user_id(request: Request, session: Session) -> Optional[int]:
    """
    The user behind a website cookie, or None. The session is looked up on
    every request, so logging out elsewhere or a password reset ends it at
    once rather than when the 15-minute token runs out.
    """
    raw = request.cookies.get(ACCESS_COOKIE)
    decoded = decode_web_token(raw) if raw else None
    if decoded is None:
        return None
    user_id, session_id = decoded
    if not web_auth.session_is_live(session, session_id, user_id):
        return None
    # Only a cookie can be sent by a browser without the page asking, so
    # only cookie requests need the cross-site check.
    require_same_site(request)
    return user_id


@router.post("/auth", response_model=AuthResponse)
def auth(body: AuthRequest, session: Session = Depends(get_session)) -> AuthResponse:
    try:
        tg_user = validate_init_data(
            body.init_data, settings.telegram_bot_token, settings.miniapp_init_data_max_age_seconds
        )
    except InitDataError:
        # One message for every reason: telling a caller *why* a forgery
        # failed only helps them make a better one. The reason is in the
        # exception for our own logs and tests.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid init data")

    # In a private chat the chat id equals the user id - that's what the bot
    # stored as telegram_chat_id when this person onboarded.
    user_id = _active_user_id(session, int(tg_user["id"]))
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not an active user")

    return AuthResponse(
        token=create_miniapp_token(user_id),
        first_name=str(tg_user.get("first_name") or ""),
        garmin_linked=_garmin_linked(session, user_id),
        gender=gender.of(session, user_id),
    )


@router.get("/me", response_model=MeResponse)
def me(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> MeResponse:
    return MeResponse(user_id=user_id, garmin_linked=_garmin_linked(session, user_id))


class WebMe(BaseModel):
    user_id: int
    display_name: str
    email: Optional[str]
    garmin_linked: bool
    gender: Optional[str] = None
    # Shows the dashboard entry; the admin routes check it again themselves.
    is_admin: bool = False


@router.get("/web/me", response_model=WebMe)
def web_me(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> WebMe:
    """Who is logged in to the website: enough for the page's header and its first screen."""
    email = session.exec(select(User.email).where(User.id == user_id)).first()
    name = session.exec(select(WebSignup.display_name).where(WebSignup.user_id == user_id)).first()
    is_admin = bool(session.exec(select(User.is_admin).where(User.id == user_id)).first())
    return WebMe(
        user_id=user_id, display_name=name or "", email=email, garmin_linked=_garmin_linked(session, user_id),
        is_admin=is_admin, gender=gender.of(session, user_id),
    )


class HistoryStatus(BaseModel):
    # "none" until the first night run creates the row; then pending,
    # running, done or paused (see app/models/history_import.py).
    status: str
    percent: int
    # The day the import has reached so far: the year view can grey out
    # everything older than this instead of drawing it as empty.
    loaded_from: Optional[str] = None


@router.get("/history-status", response_model=HistoryStatus)
def history_status(
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> HistoryStatus:
    record = session.exec(select(HistoryImport).where(HistoryImport.user_id == user_id)).first()
    if record is None:
        return HistoryStatus(status="none", percent=0)
    # next_date is the next day still to fetch, so the loaded range starts the day after it.
    loaded_from = record.oldest_date if record.status == "done" else record.next_date + timedelta(days=1)
    return HistoryStatus(status=record.status, percent=record.percent, loaded_from=loaded_from.isoformat())


# --- the workouts tab -------------------------------------------------------
# kind/offset as in the page's period selector; the year's offset is fixed
# at 0 there, but accepted here so a later "last year" view needs no change.
_KIND = Query("week", pattern="^(week|month|year)$")
_OFFSET = Query(0, ge=0, le=60)


@router.get("/workouts")
def workouts(
    kind: str = _KIND, offset: int = _OFFSET,
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    return workout_stats.summary(session, user_id, kind, offset, clock.today())


@router.get("/load")
def load(
    kind: str = _KIND, offset: int = _OFFSET,
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    return workout_stats.load_series(session, user_id, kind, offset, clock.today())


@router.get("/calendar")
def calendar(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return workout_stats.calendar(session, user_id, clock.today())


# --- today, health, goals, records -------------------------------------------


@router.get("/today")
def today(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return dashboard_stats.today(session, user_id, clock.today())


# Not /api/health: that path is the liveness check (app/webapp.py).
@router.get("/health-metrics")
def health_metrics(
    kind: str = _KIND, offset: int = _OFFSET,
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    return dashboard_stats.health(session, user_id, kind, offset, clock.today())


@router.get("/health-day")
def health_day_view(
    offset: int = Query(0, ge=0, le=health_day.MAX_OFFSET),
    user_id: int = Depends(get_miniapp_user_id),
) -> dict:
    """
    The last 24 hours (offset 0), or a whole earlier day. Answered at once
    from the cache when it can be; otherwise a worker job fetches it from
    Garmin, and the page waits on /api/chat/job/{id}.
    """
    ready = health_day.from_cache(user_id, offset)
    if ready is not None:
        return {"day": ready}
    if not rate_limit.hit(f"health-day:{user_id}", 20, window_seconds=10 * 60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="יותר מדי בקשות. נסה שוב בעוד כמה דקות.")
    from app.routers.chat import _start  # the shared job owner check and polling

    return {"job": _start(user_id, "app.tasks.health_day_task", [user_id, offset])}


@router.get("/health-day/latest")
def health_day_latest(user_id: int = Depends(get_miniapp_user_id)) -> dict:
    """The newest day already here, for when today is empty; null when there is none."""
    return {"day": health_day.latest_cached(user_id)}


@router.get("/goals")
def goals(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return dashboard_stats.goals(session, user_id, clock.today())


@router.get("/records")
def records(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return dashboard_stats.records(session, user_id, clock.today())


# --- single workouts -------------------------------------------------------------


@router.get("/activities")
def activities(
    before: Optional[int] = Query(None, ge=1), limit: int = Query(30, ge=1, le=100),
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    return activity_page.recent(session, user_id, before, limit)


# Before /activities/{activity_id}, which would read "month" as an id.
@router.get("/activities/month")
def activities_month(
    month: str = Query(pattern=r"^20\d\d-(0[1-9]|1[0-2])$"),
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    return activity_page.month(session, user_id, date.fromisoformat(f"{month}-01"))


@router.get("/muscles")
def muscle_map(
    days: int = Query(30, ge=7, le=365),
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    return muscles.window(session, user_id, clock.today(), days)


@router.get("/activities/{activity_id}")
def activity(
    activity_id: int, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    page = activity_page.page(session, user_id, activity_id)
    if page is None:
        # Not "forbidden": someone else's workout simply doesn't exist for this user.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    if page["status"] == "missing":
        page["status"] = activity_page.request_detail(activity_id)
    return page


# --- notifications (the bell) ----------------------------------------------------
# Everything the bot sent without being asked (app/services/notifications.py).
# Mark-as-read is the one write this API makes, and its role may change
# nothing but notification.read_at.


@router.get("/notifications")
def notification_list(
    before: Optional[int] = Query(None, ge=1), limit: int = Query(20, ge=1, le=50),
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    result = notifications.page(session, user_id, before, limit)
    # The first page is where an empty screen would be seen; asking there is
    # what lazily fills in messages from before the table existed.
    result["backfilling"] = notifications.request_backfill(user_id) if before is None else False
    return result


@router.get("/notifications/unread")
def notification_unread(
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    # Also asked here: the bell polls this from the moment the app opens, so
    # the backfill has usually finished before anyone taps it.
    notifications.request_backfill(user_id)
    return {"unread": notifications.unread_count(session, user_id)}


class MarkRead(BaseModel):
    ids: list[int] = []
    all: bool = False


@router.post("/notifications/read")
def notification_mark_read(
    body: MarkRead, user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session),
) -> dict:
    if len(body.ids) > 200:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="too many ids")
    return {"unread": notifications.mark_read(session, user_id, body.ids, everything=body.all)}


# --- freshness -------------------------------------------------------------------


@router.get("/sync-status")
def sync_status(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    """When we last pulled from Garmin, and whether a pull is running now."""
    return app_sync.status(session, user_id)


@router.post("/sync")
def sync_now(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    """
    Queues the same sync as the bot's 🔄 button - nothing is written here,
    so the read-only role is enough. Always 200: every outcome is something
    the page says in words, not an error (see app_sync.request_sync).
    """
    health_day.forget(user_id)  # the day view then shows what the sync brings
    return {"status": app_sync.request_sync(session, user_id)}
