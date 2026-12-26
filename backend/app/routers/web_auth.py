"""
Website login over HTTP: /api/web/auth/*. Every rule is in
services/web_auth.py; this file turns requests into calls and answers into
cookies.

The browser holds two HttpOnly cookies, which page scripts cannot read - so
an injected script cannot steal them:
  ga_access   a 15-minute JWT, sent with every /api request
  ga_refresh  a 30-day random token, sent only to /api/web/auth (path), and
              only from our own pages (SameSite=Strict)

Cross-site requests: every POST here needs the X-Requested-With header
(app/core/web_cookies.py) - including login itself, so nobody can log a
visitor into the attacker's own account.

Emails are sent by the worker (app.tasks.send_email_task), by name: this
process neither waits on SMTP nor needs to import the worker's code.
"""

import logging
import unicodedata
from typing import Annotated, Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, BeforeValidator, Field
from sqlmodel import Session, select

from app.celery_app import celery_app
from app.core.config import settings
from app.core.email import sender_address
from app.core.security import create_web_token, password_problem
from app.core.web_cookies import ACCESS_COOKIE, ACCESS_PATH, REFRESH_COOKIE, REFRESH_PATH, require_same_site
from app.db.session import get_session
from app.models.user import User
from app.models.web_auth import SIGNUP_APPROVED
from app.routers.miniapp import get_miniapp_user_id
from app.schemas.user import NormalizedEmail
from app.services import audit, passkeys, rate_limit, web_auth, web_emails

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/web/auth", tags=["web-auth"], dependencies=[Depends(require_same_site)])


# --- helpers -------------------------------------------------------------------

def _client_ip(request: Request) -> str:
    # uvicorn runs with --proxy-headers behind Caddy, so this is the visitor's
    # address, not Caddy's. The port is never exposed directly.
    return request.client.host if request.client else "unknown"


def _client_network(request: Request) -> str:
    """The visitor as the limits count them (rate_limit.network); the log keeps the full address."""
    return rate_limit.network(_client_ip(request))


# Login attempts for one address of ours. web_login_attempts_per_email (5) is
# for one visitor: counted for everyone together, a stranger failing on
# purpose would keep the owner out. This is for all visitors together, so
# guessing from many places still ends - at most 30 x 96 = 2,880 a day,
# against passwords of ten characters or more. Reaching it takes six
# networks at once, and then a passkey still lets the owner in.
LOGIN_CEILING_PER_EMAIL = 30


def _limit(key: str, limit: int) -> None:
    if not rate_limit.hit(key, limit):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many attempts - try again in a few minutes",
        )


def _check_password(password: str) -> None:
    problem = password_problem(password)
    if problem:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=problem)


def _send_email(message: web_emails.Email) -> None:
    celery_app.send_task("app.tasks.send_email_task", args=[message.to, message.subject, message.body])


def _set_session_cookies(response: Response, user_id: int, session_id: int, refresh_token: str) -> None:
    secure = settings.web_cookie_secure
    response.set_cookie(
        ACCESS_COOKIE,
        create_web_token(user_id, session_id),
        max_age=settings.web_access_token_minutes * 60,
        path=ACCESS_PATH,
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        max_age=settings.web_session_days * 24 * 3600,
        path=REFRESH_PATH,
        httponly=True,
        secure=secure,
        samesite="strict",
    )


def _clear_session_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path=ACCESS_PATH)
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH)


# --- requests ------------------------------------------------------------------

def _storable(value: Any) -> Any:
    """
    JSON may carry half of a surrogate pair. Cleaned before pydantic looks:
    its refusal would quote the text, which can't be sent back, and that is a 500.
    """
    return value.encode("utf-8", "replace").decode() if isinstance(value, str) else value


def _clean_name(value: str) -> str:
    """A name goes to Postgres, emails and Telegram messages: no control characters in it."""
    name = "".join(c for c in value if unicodedata.category(c) != "Cc").strip()
    if not name:
        raise ValueError("a name is needed")
    return name


Text = Annotated[str, BeforeValidator(_storable)]
DisplayName = Annotated[Text, AfterValidator(_clean_name)]


class RegisterRequest(BaseModel):
    email: NormalizedEmail
    password: Text = Field(max_length=200)
    display_name: DisplayName = Field(min_length=1, max_length=60)
    accept_terms: bool


class TokenRequest(BaseModel):
    token: Text = Field(max_length=200)


class LoginRequest(BaseModel):
    email: NormalizedEmail
    password: Text = Field(max_length=200)


class LinkRequest(BaseModel):
    token: Text = Field(max_length=200)
    email: NormalizedEmail
    password: Text = Field(max_length=200)
    display_name: DisplayName = Field(min_length=1, max_length=60)


class TelegramLinkResponse(BaseModel):
    url: str


class ForgotRequest(BaseModel):
    email: NormalizedEmail


class ResetRequest(BaseModel):
    token: Text = Field(max_length=200)
    password: Text = Field(max_length=200)


class StatusResponse(BaseModel):
    status: str


class SenderResponse(BaseModel):
    email: Optional[str]


@router.get("/sender", response_model=SenderResponse)
def sender() -> SenderResponse:
    """
    The address our emails come from, shown on every "check your email"
    screen - so a message from an unfamiliar Gmail address isn't mistaken
    for spam. Null when this server sends no email.
    """
    return SenderResponse(email=sender_address() if settings.is_email_configured else None)


# --- signup --------------------------------------------------------------------

@router.post("/register", response_model=StatusResponse, status_code=status.HTTP_202_ACCEPTED)
def register(body: RegisterRequest, request: Request, session: Session = Depends(get_session)) -> StatusResponse:
    """
    Always the same answer, "check your email", whether the address is new,
    already a member or already waiting: the difference is told only to the
    inbox, so this form cannot be used to find out who is registered.
    """
    _limit(f"signup-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    # Every attempt sends an email to the address typed in, so without a cap
    # per address this form could flood a stranger's inbox from many IPs.
    _limit(f"signup-email:{body.email}", settings.web_login_attempts_per_email)
    if not body.accept_terms:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="יש לאשר את תנאי השימוש")
    _check_password(body.password)

    outcome = web_auth.register(session, body.email, body.password, body.display_name)
    audit.record(session, audit.SIGNUP, ip=_client_ip(request), detail={"new": bool(outcome.verify_token)})
    if outcome.verify_token:
        _send_email(web_emails.verify_email(body.email, body.display_name, outcome.verify_token))
    else:
        _send_email(web_emails.already_registered(body.email))
    return StatusResponse(status="check_email")


@router.post("/verify", response_model=StatusResponse)
def verify(body: TokenRequest, request: Request, session: Session = Depends(get_session)) -> StatusResponse:
    _limit(f"token-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    signup = web_auth.verify_email(session, body.token)
    if signup is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid or expired link")
    if signup.status == SIGNUP_APPROVED:
        # A Telegram member's own account: done, no owner involved. They are
        # told in the bot too, with a way to undo it if it wasn't them.
        audit.record(session, audit.WEB_LOGIN_ADDED, user_id=signup.user_id, ip=_client_ip(request))
        celery_app.send_task("app.tasks.notify_user_of_web_login_task", args=[signup.user_id])
        return StatusResponse(status="linked")
    # The owner is asked in the bot, by the worker: this process has no
    # Telegram token to spare and no reason to wait for Telegram.
    celery_app.send_task("app.tasks.notify_admin_of_web_signup_task", args=[signup.id])
    return StatusResponse(status="pending")


# --- an existing Telegram member adds a website login ------------------------------

LINK_REFUSALS = {
    web_auth.LINK_BAD_TOKEN: (
        status.HTTP_400_BAD_REQUEST,
        "הקישור לא תקף, כבר נוצל או שפג תוקפו. בקש קישור חדש בבוט עם הפקודה /website.",
    ),
    web_auth.LINK_EMAIL_TAKEN: (
        status.HTTP_409_CONFLICT,
        "הכתובת הזו כבר רשומה לחשבון אחר. בקש קישור חדש בבוט ונסה כתובת אחרת.",
    ),
    web_auth.LINK_ALREADY: (
        status.HTTP_409_CONFLICT,
        "לחשבון הזה כבר יש כניסה לאתר. התחבר עם המייל והסיסמה, או השתמש ב\"שכחתי סיסמה\".",
    ),
}


@router.post("/link", response_model=StatusResponse, status_code=status.HTTP_202_ACCEPTED)
def link_telegram_account(body: LinkRequest, request: Request, session: Session = Depends(get_session)) -> StatusResponse:
    """The form opened from the bot's /website link (services/web_auth.start_link)."""
    _limit(f"token-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    _check_password(body.password)
    outcome = web_auth.start_link(session, body.token, body.email, body.password, body.display_name)
    if outcome.status != web_auth.LINK_OK:
        code, message = LINK_REFUSALS[outcome.status]
        raise HTTPException(status_code=code, detail=message)
    _send_email(web_emails.link_verify_email(body.email, body.display_name, outcome.verify_token))
    return StatusResponse(status="check_email")


@router.post("/telegram-link", response_model=TelegramLinkResponse)
def telegram_link(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> TelegramLinkResponse:
    """
    Where the website's "continue in Telegram" button goes: straight to the
    bot for a member who already has Telegram, or to the bot with a one-time
    code that joins this Telegram to the account (bot/web_link.py).
    """
    username = settings.telegram_bot_username.lstrip("@")
    if not username:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="bot not configured")
    chat_id = session.exec(select(User.telegram_chat_id).where(User.id == user_id)).first()
    if chat_id is not None:
        return TelegramLinkResponse(url=f"https://t.me/{username}")
    return TelegramLinkResponse(url=f"https://t.me/{username}?start={web_auth.telegram_link_token(session, user_id)}")


# --- login ---------------------------------------------------------------------

@router.post("/login", response_model=StatusResponse)
def login(
    body: LoginRequest, request: Request, response: Response, session: Session = Depends(get_session)
) -> StatusResponse:
    ip = _client_ip(request)
    typos = f"login-email:{body.email}:{_client_network(request)}"
    _limit(f"login-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    _limit(typos, settings.web_login_attempts_per_email)
    _limit(f"login-email:{body.email}", LOGIN_CEILING_PER_EMAIL)

    outcome, user_id = web_auth.log_in(session, body.email, body.password)
    if outcome == web_auth.LOGIN_PENDING:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="pending approval")
    if outcome != web_auth.LOGIN_OK:
        logger.info("Failed website login from %s", ip)
        # The account it was aimed at, if any - never the address typed in.
        audit.record(session, audit.LOGIN_FAILED, user_id=web_auth.user_id_for_email(session, body.email), ip=ip)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="wrong email or password")

    # The owner's own typos stop counting once they get in. The per-address
    # count stays: it is about where attempts come from, not who succeeds.
    rate_limit.clear(typos)
    web_session, refresh_token = web_auth.start_session(session, user_id, request.headers.get("user-agent"))
    _set_session_cookies(response, user_id, web_session.id, refresh_token)
    logger.info("Website login: user %s, session %s", user_id, web_session.id)
    audit.record(session, audit.LOGIN_OK, user_id=user_id, ip=ip, detail={"session": web_session.id})
    return StatusResponse(status="ok")


@router.post("/refresh", response_model=StatusResponse)
def refresh(request: Request, response: Response, session: Session = Depends(get_session)):
    raw = request.cookies.get(REFRESH_COOKIE)
    result = web_auth.refresh(session, raw) if raw else None
    if result is None:
        # A response of our own rather than HTTPException, which would drop
        # the headers that clear the dead cookies.
        refused = JSONResponse({"detail": "logged out"}, status_code=status.HTTP_401_UNAUTHORIZED)
        _clear_session_cookies(refused)
        return refused
    web_session, new_raw = result
    _set_session_cookies(response, web_session.user_id, web_session.id, new_raw)
    return StatusResponse(status="ok")


@router.post("/logout-all", response_model=StatusResponse)
def logout_everywhere(
    request: Request,
    response: Response,
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> StatusResponse:
    """Every browser this person is logged in on, including this one."""
    ended = web_auth.end_all_sessions(session, user_id)
    audit.record(session, audit.LOGOUT_ALL, user_id=user_id, ip=_client_ip(request), detail={"ended": ended})
    _clear_session_cookies(response)
    logger.info("User %s logged out everywhere (%s sessions)", user_id, ended)
    return StatusResponse(status="ok")


@router.post("/logout", response_model=StatusResponse)
def logout(request: Request, response: Response, session: Session = Depends(get_session)) -> StatusResponse:
    raw = request.cookies.get(REFRESH_COOKIE)
    if raw:
        web_auth.end_session(session, raw)
    _clear_session_cookies(response)
    return StatusResponse(status="ok")


# --- password reset ------------------------------------------------------------

@router.post("/password/forgot", response_model=StatusResponse, status_code=status.HTTP_202_ACCEPTED)
def forgot_password(
    body: ForgotRequest, request: Request, later: BackgroundTasks, session: Session = Depends(get_session)
) -> StatusResponse:
    """
    The same answer for every address, for the same reason as register - and
    in the same time: only a member's address has anything to write and send,
    so that waits until the answer has gone.
    """
    _limit(f"forgot-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    _limit(f"forgot-email:{body.email}", settings.web_login_attempts_per_email)
    later.add_task(_send_reset_link, session.get_bind(), body.email)
    return StatusResponse(status="check_email")


def _send_reset_link(bind, email: str) -> None:
    """After the response, when the request's own session is already closed."""
    try:
        with Session(bind) as session:
            token = web_auth.request_reset(session, email)
        if token:
            _send_email(web_emails.reset_password(email, token))
    except Exception:
        logger.exception("Could not send a password reset link")


@router.post("/password/reset", response_model=StatusResponse)
def reset_password(body: ResetRequest, request: Request, session: Session = Depends(get_session)) -> StatusResponse:
    _limit(f"token-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    _check_password(body.password)
    user_id = web_auth.reset_password(session, body.token, body.password)
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid or expired link")
    logger.info("Password reset for user %s - all web sessions ended", user_id)
    audit.record(session, audit.PASSWORD_RESET, user_id=user_id, ip=_client_ip(request))
    return StatusResponse(status="ok")



# --- passkeys --------------------------------------------------------------------
# Face ID, a fingerprint or a security key in place of the password
# (services/passkeys.py). Adding and removing one needs a login; logging in
# with one counts against the same per-address limit as a password.


class PasskeyFinish(BaseModel):
    flow: Text = Field(max_length=64)
    # The browser's PublicKeyCredential as JSON; py_webauthn checks every field.
    credential: dict


class PasskeyStart(BaseModel):
    flow: str
    options: dict


def _passkey_refused(exc: passkeys.PasskeyError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/passkeys")
def list_passkeys(user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)) -> dict:
    return {"passkeys": passkeys.listing(session, user_id)}


@router.post("/passkeys/register/start", response_model=PasskeyStart)
def passkey_register_start(
    user_id: int = Depends(get_miniapp_user_id), session: Session = Depends(get_session)
) -> PasskeyStart:
    _limit(f"passkey-add:{user_id}", 10)
    try:
        flow, options = passkeys.registration_options(session, user_id)
    except passkeys.PasskeyError as exc:
        raise _passkey_refused(exc)
    return PasskeyStart(flow=flow, options=options)


@router.post("/passkeys/register/finish", response_model=StatusResponse)
def passkey_register_finish(
    body: PasskeyFinish,
    request: Request,
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> StatusResponse:
    try:
        passkey = passkeys.register(session, user_id, body.flow, body.credential, request.headers.get("user-agent"))
    except passkeys.PasskeyError as exc:
        raise _passkey_refused(exc)
    audit.record(session, audit.PASSKEY_ADDED, user_id=user_id, ip=_client_ip(request), detail={"name": passkey.name})
    return StatusResponse(status="ok")


@router.post("/passkeys/{passkey_id}/delete", response_model=StatusResponse)
def passkey_delete(
    passkey_id: int,
    request: Request,
    user_id: int = Depends(get_miniapp_user_id),
    session: Session = Depends(get_session),
) -> StatusResponse:
    if not passkeys.remove(session, user_id, passkey_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such passkey")
    audit.record(session, audit.PASSKEY_REMOVED, user_id=user_id, ip=_client_ip(request))
    return StatusResponse(status="ok")


@router.post("/passkeys/login/start", response_model=PasskeyStart)
def passkey_login_start(request: Request) -> PasskeyStart:
    _limit(f"login-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    flow, options = passkeys.login_options()
    return PasskeyStart(flow=flow, options=options)


@router.post("/passkeys/login/finish", response_model=StatusResponse)
def passkey_login_finish(
    body: PasskeyFinish, request: Request, response: Response, session: Session = Depends(get_session)
) -> StatusResponse:
    ip = _client_ip(request)
    # Its own count: a login is a start and a finish, and sharing one would halve it.
    _limit(f"passkey-finish-ip:{_client_network(request)}", settings.web_login_attempts_per_ip)
    try:
        user_id = passkeys.log_in(session, body.flow, body.credential)
    except passkeys.PasskeyError as exc:
        logger.info("Failed passkey login from %s", ip)
        audit.record(session, audit.LOGIN_FAILED, ip=ip, detail={"via": "passkey"})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    web_session, refresh_token = web_auth.start_session(session, user_id, request.headers.get("user-agent"))
    _set_session_cookies(response, user_id, web_session.id, refresh_token)
    logger.info("Website passkey login: user %s, session %s", user_id, web_session.id)
    audit.record(session, audit.LOGIN_OK, user_id=user_id, ip=ip, detail={"session": web_session.id, "via": "passkey"})
    return StatusResponse(status="ok")
