"""
Website login: everything between "I'd like to join" and a logged-in browser.

The HTTP layer (app/routers/web_auth.py) only parses requests and sets
cookies; every rule lives here, where it can be tested without a browser.

The path through it:

  register      -> web_signup (unverified) + an emailed verification link
  verify_email  -> web_signup (pending); the owner is asked in the bot
  decide_signup -> (bot, owner only) a User row, or a rejection
  log_in        -> a web_session, i.e. a refresh token for the browser
  refresh       -> the same session with a new refresh token (rotation)
  request_reset / reset_password -> a new password, every session ended

Two rules run through all of it:

  - Nothing reveals whether an email is registered. Signup, login and reset
    answer the same way for a known and an unknown address; the difference
    is only ever told to the address itself, by email.
  - Secrets are stored as hashes. A copy of the database holds no working
    link, session or password.

Everything except decide_signup runs in the public API process, as the
web_rw database role, which may read only some columns of `user` (see the
web_rw_role migration). So those functions name their columns and never
load a whole User row - a whole-row load would be refused by the database.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, select, update

from app.core.config import settings
from app.core.security import (
    hash_password,
    hash_secret_token,
    new_secret_token,
    verify_password_or_dummy,
)
from app.models.user import User
from app.models.web_auth import (
    PURPOSE_RESET_PASSWORD,
    PURPOSE_VERIFY_EMAIL,
    SIGNUP_APPROVED,
    SIGNUP_PENDING,
    SIGNUP_REJECTED,
    SIGNUP_UNVERIFIED,
    AuthToken,
    WebSession,
    WebSignup,
    naive_now,
)

logger = logging.getLogger(__name__)


def normalize_email(email: str) -> str:
    return email.strip().lower()


# --- one-time links ------------------------------------------------------------

def _issue_token(session: Session, purpose: str, lifetime: timedelta, *, signup_id=None, user_id=None) -> str:
    """
    A fresh link, after cancelling every earlier unused one for the same
    purpose and person: only the newest email works, so an old one found
    in an inbox later is worthless.
    """
    owner = AuthToken.signup_id == signup_id if signup_id is not None else AuthToken.user_id == user_id
    for old in session.exec(
        select(AuthToken).where(AuthToken.purpose == purpose, owner, AuthToken.used_at.is_(None))
    ).all():
        old.used_at = naive_now()
        session.add(old)

    raw = new_secret_token()
    session.add(
        AuthToken(
            purpose=purpose,
            token_hash=hash_secret_token(raw),
            signup_id=signup_id,
            user_id=user_id,
            expires_at=naive_now() + lifetime,
        )
    )
    return raw


def _redeem_token(session: Session, purpose: str, raw: str) -> Optional[AuthToken]:
    """The token, marked used, if it is valid for this purpose; None otherwise."""
    token = session.exec(select(AuthToken).where(AuthToken.token_hash == hash_secret_token(raw))).first()
    if token is None or token.purpose != purpose or token.used_at is not None or token.expires_at < naive_now():
        return None
    token.used_at = naive_now()
    session.add(token)
    return token


# --- signup --------------------------------------------------------------------

@dataclass
class RegisterOutcome:
    """What to email. Exactly one of the two is set; the page is told neither."""

    verify_token: Optional[str] = None  # a new or renewed signup: send the verification link
    already_known: bool = False  # the address is already a member or a decided request


def register(session: Session, email: str, password: str, display_name: str) -> RegisterOutcome:
    email = normalize_email(email)

    if session.exec(select(User.id).where(User.email == email)).first() is not None:
        return RegisterOutcome(already_known=True)

    signup = session.exec(select(WebSignup).where(WebSignup.email == email)).first()
    if signup is not None and signup.status != SIGNUP_UNVERIFIED:
        return RegisterOutcome(already_known=True)

    if signup is None:
        signup = WebSignup(
            email=email,
            password_hash=hash_password(password),
            display_name=display_name.strip(),
            terms_accepted_at=naive_now(),
        )
    else:
        # Registering again before verifying: the newest form wins, and the
        # link from the earlier one stops working (_issue_token). Someone who
        # typed another person's address can't keep a password in place -
        # whoever opens the newest link from that inbox is the one who set it.
        signup.password_hash = hash_password(password)
        signup.display_name = display_name.strip()
        signup.terms_accepted_at = naive_now()
    session.add(signup)
    session.flush()

    token = _issue_token(
        session, PURPOSE_VERIFY_EMAIL, timedelta(hours=settings.web_verify_link_hours), signup_id=signup.id
    )
    session.commit()
    return RegisterOutcome(verify_token=token)


def verify_email(session: Session, raw_token: str) -> Optional[WebSignup]:
    """
    The signup, now waiting for the owner - or None for a bad, used or
    expired link. The caller asks the owner; nothing else happens until then.
    """
    token = _redeem_token(session, PURPOSE_VERIFY_EMAIL, raw_token)
    if token is None or token.signup_id is None:
        session.rollback()
        return None
    signup = session.get(WebSignup, token.signup_id)
    if signup is None or signup.status != SIGNUP_UNVERIFIED:
        session.rollback()
        return None
    signup.status = SIGNUP_PENDING
    signup.email_verified_at = naive_now()
    session.add(signup)
    session.commit()
    session.refresh(signup)
    return signup


def pending_signups(session: Session) -> list[WebSignup]:
    return list(
        session.exec(
            select(WebSignup).where(WebSignup.status == SIGNUP_PENDING).order_by(WebSignup.requested_at)
        ).all()
    )


@dataclass
class Decision:
    signup: WebSignup
    user: Optional[User] = None  # set when approved
    full: bool = False  # approval refused: MAX_USERS reached


def decide_signup(session: Session, signup_id: int, approved: bool) -> Optional[Decision]:
    """
    The owner's answer, from the bot. Runs with the bot's full database
    rights: creating a User is the one write the website never gets.
    None if there is no pending request with this id (already decided, or
    never verified).
    """
    from app.services.signup_control import is_full  # here, to keep this module light for the API

    signup = session.get(WebSignup, signup_id)
    if signup is None or signup.status != SIGNUP_PENDING:
        return None

    if not approved:
        signup.status = SIGNUP_REJECTED
        signup.decided_at = naive_now()
        session.add(signup)
        session.commit()
        return Decision(signup=signup)

    # The same cap the bot applies: MAX_USERS counts every User, whichever
    # door they came through.
    if is_full(session):
        return Decision(signup=signup, full=True)

    user = User(
        email=signup.email,
        hashed_password=signup.password_hash,
        is_active=True,
        terms_accepted_at=signup.terms_accepted_at,
    )
    session.add(user)
    session.flush()
    signup.status = SIGNUP_APPROVED
    signup.decided_at = naive_now()
    signup.user_id = user.id
    session.add(signup)
    session.commit()
    session.refresh(user)
    session.refresh(signup)
    return Decision(signup=signup, user=user)


# --- login and sessions --------------------------------------------------------

LOGIN_OK = "ok"
LOGIN_FAILED = "failed"
LOGIN_PENDING = "pending"  # right password, but the owner hasn't approved yet


def log_in(session: Session, email: str, password: str) -> tuple[str, Optional[int]]:
    """
    (outcome, user id). One bcrypt check whatever happens, so the time taken
    doesn't say whether the address exists. "Pending" is told only after the
    password matched: it reveals nothing to someone who doesn't already know
    the password.
    """
    email = normalize_email(email)
    user = session.exec(
        select(User.id, User.hashed_password, User.is_active).where(User.email == email)
    ).first()

    if user is not None:
        if verify_password_or_dummy(password, user.hashed_password) and user.is_active:
            return LOGIN_OK, user.id
        return LOGIN_FAILED, None

    signup = session.exec(select(WebSignup).where(WebSignup.email == email)).first()
    if signup is not None and signup.status in (SIGNUP_UNVERIFIED, SIGNUP_PENDING):
        if verify_password_or_dummy(password, signup.password_hash):
            return LOGIN_PENDING, None
        return LOGIN_FAILED, None

    verify_password_or_dummy(password, None)
    return LOGIN_FAILED, None


def start_session(session: Session, user_id: int, user_agent: Optional[str]) -> tuple[WebSession, str]:
    """A new browser session. Returns it and the raw refresh token, which only the cookie keeps."""
    raw = new_secret_token()
    web_session = WebSession(
        user_id=user_id,
        refresh_hash=hash_secret_token(raw),
        expires_at=naive_now() + timedelta(days=settings.web_session_days),
        user_agent=(user_agent or "")[:200] or None,
    )
    session.add(web_session)
    session.commit()
    session.refresh(web_session)
    return web_session, raw


def refresh(session: Session, raw: str) -> Optional[tuple[WebSession, str]]:
    """
    Trades a refresh token for a new one (rotation). None if it is not a
    live session's current token.

    A token that is the session's *previous* one has already been traded
    in. Either the browser and a thief both hold it, or a request raced -
    and there is no telling which, so the whole session ends. The real user
    logs in again; the thief's copy is dead either way.
    """
    hashed = hash_secret_token(raw)
    now = naive_now()

    web_session = session.exec(select(WebSession).where(WebSession.refresh_hash == hashed)).first()
    if web_session is None:
        replayed = session.exec(select(WebSession).where(WebSession.previous_refresh_hash == hashed)).first()
        if replayed is not None and replayed.revoked_at is None:
            logger.warning("Refresh token reuse on web session %s - revoking it", replayed.id)
            replayed.revoked_at = now
            session.add(replayed)
            session.commit()
        return None

    if web_session.revoked_at is not None or web_session.expires_at < now:
        return None
    if not _user_still_allowed(session, web_session.user_id):
        return None

    new_raw = new_secret_token()
    web_session.previous_refresh_hash = web_session.refresh_hash
    web_session.refresh_hash = hash_secret_token(new_raw)
    web_session.last_used_at = now
    session.add(web_session)
    session.commit()
    session.refresh(web_session)
    return web_session, new_raw


def session_is_live(session: Session, session_id: int, user_id: int) -> bool:
    """Checked on every request: a session ended elsewhere stops working at once."""
    web_session = session.get(WebSession, session_id)
    return (
        web_session is not None
        and web_session.user_id == user_id
        and web_session.revoked_at is None
        and web_session.expires_at >= naive_now()
    )


def end_session(session: Session, raw: str) -> None:
    web_session = session.exec(
        select(WebSession).where(WebSession.refresh_hash == hash_secret_token(raw))
    ).first()
    if web_session is not None and web_session.revoked_at is None:
        web_session.revoked_at = naive_now()
        session.add(web_session)
        session.commit()


def end_all_sessions(session: Session, user_id: int) -> int:
    now = naive_now()
    live = session.exec(
        select(WebSession).where(WebSession.user_id == user_id, WebSession.revoked_at.is_(None))
    ).all()
    for web_session in live:
        web_session.revoked_at = now
        session.add(web_session)
    session.commit()
    return len(live)


def _user_still_allowed(session: Session, user_id: int) -> bool:
    is_active = session.exec(select(User.is_active).where(User.id == user_id)).first()
    return bool(is_active)


# --- password reset ------------------------------------------------------------

def request_reset(session: Session, email: str) -> Optional[str]:
    """A reset link for a member's address; None for any other address (nothing is sent)."""
    user = session.exec(select(User.id, User.is_active).where(User.email == normalize_email(email))).first()
    if user is None or not user.is_active:
        return None
    raw = _issue_token(
        session, PURPOSE_RESET_PASSWORD, timedelta(minutes=settings.web_reset_link_minutes), user_id=user.id
    )
    session.commit()
    return raw


def reset_password(session: Session, raw_token: str, new_password: str) -> Optional[int]:
    """
    Sets the new password and ends every session: whoever knew the old
    password may still be logged in somewhere, and a reset is exactly when
    that should stop. Returns the user id; None for a bad, used or expired
    link.
    """
    token = _redeem_token(session, PURPOSE_RESET_PASSWORD, raw_token)
    if token is None or token.user_id is None:
        session.rollback()
        return None
    user_id = token.user_id
    if not _user_still_allowed(session, user_id):
        session.rollback()
        return None
    session.exec(update(User).where(User.id == user_id).values(hashed_password=hash_password(new_password)))
    session.commit()
    end_all_sessions(session, user_id)
    return user_id
