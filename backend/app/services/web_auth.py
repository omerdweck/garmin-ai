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

A Telegram member adding a website login to the account they already have:

  issue_link_token -> (bot) a one-time link, sent to the member's own chat
  start_link       -> web_signup (linking) for that user + a verification email
  verify_email     -> the email and password are set on the existing user
  undo_link        -> (bot) "that wasn't me": the website login is removed

And the other way, a website member opening the bot:

  telegram_link_token -> (website) a one-time code inside a t.me link
  peek_web_link / accept_web_link -> (bot) after the member confirms, this
                         Telegram chat joins the account they are logged in to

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

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, delete, or_, select, update

from app.core.config import settings
from app.services import audit
from app.core.security import (
    hash_password,
    hash_secret_token,
    new_secret_token,
    verify_password_or_dummy,
)
from app.models.garmin_handoff import GarminTokenHandoff
from app.models.passkey import Passkey
from app.models.user import User
from app.models.web_auth import (
    PURPOSE_LINK_TELEGRAM,
    PURPOSE_LINK_WEB,
    PURPOSE_RESET_PASSWORD,
    PURPOSE_VERIFY_EMAIL,
    SIGNUP_APPROVED,
    SIGNUP_LINKING,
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


def _valid_token(session: Session, purpose: str, raw: str, *, lock: bool = False) -> Optional[AuthToken]:
    """
    An unused, unexpired token, or None. `lock` holds the row until the
    transaction ends: two requests with the same link then take turns, and
    Postgres checks the conditions again for the second, which finds it used.
    """
    query = select(AuthToken).where(
        AuthToken.token_hash == hash_secret_token(raw),
        AuthToken.purpose == purpose,
        AuthToken.used_at.is_(None),
        AuthToken.expires_at >= naive_now(),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.exec(query).first()


def _redeem_token(session: Session, purpose: str, raw: str) -> Optional[AuthToken]:
    """The token, marked used, if it is valid for this purpose; None otherwise."""
    token = _valid_token(session, purpose, raw, lock=True)
    if token is None:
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
    # Hashed before the address is looked up, used or not: it is most of the
    # time this takes, so skipping it for a member would name the members.
    password_hash = hash_password(password)
    try:
        return _register(session, normalize_email(email), password_hash, display_name)
    except IntegrityError:
        # The same form twice at once: the other one has just created the
        # signup, so this is now "registering again".
        session.rollback()
        return _register(session, normalize_email(email), password_hash, display_name)


def _register(session: Session, email: str, password_hash: str, display_name: str) -> RegisterOutcome:
    if session.exec(select(User.id).where(User.email == email)).first() is not None:
        return RegisterOutcome(already_known=True)

    signup = session.exec(select(WebSignup).where(WebSignup.email == email)).first()
    if signup is not None and signup.status != SIGNUP_UNVERIFIED:
        return RegisterOutcome(already_known=True)

    if signup is None:
        signup = WebSignup(
            email=email,
            password_hash=password_hash,
            display_name=display_name.strip(),
            terms_accepted_at=naive_now(),
        )
    else:
        # Registering again before verifying: the newest form wins, and the
        # link from the earlier one stops working (_issue_token). Someone who
        # typed another person's address can't keep a password in place -
        # whoever opens the newest link from that inbox is the one who set it.
        signup.password_hash = password_hash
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
    The signup after its email link was opened - or None for a bad, used or
    expired link. Two kinds:
      - a new person: now `pending`; the caller asks the owner.
      - a member linking their account: now `approved`, and the email and
        password are on their User - they can log in at once.
    """
    token = _redeem_token(session, PURPOSE_VERIFY_EMAIL, raw_token)
    if token is None or token.signup_id is None:
        session.rollback()
        return None
    signup = session.get(WebSignup, token.signup_id)
    if signup is None or signup.status not in (SIGNUP_UNVERIFIED, SIGNUP_LINKING):
        session.rollback()
        return None

    signup.email_verified_at = naive_now()
    if signup.status == SIGNUP_LINKING:
        if not _complete_link(session, signup):
            session.rollback()
            return None
    else:
        signup.status = SIGNUP_PENDING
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

    # Locked: the dashboard and the bot can both answer, and only one may.
    signup = session.get(WebSignup, signup_id, with_for_update=True, populate_existing=True)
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
        display_name=signup.display_name,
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


# --- linking an existing Telegram account ----------------------------------------

LINK_LIFETIME = timedelta(minutes=15)

LINK_OK = "ok"
LINK_BAD_TOKEN = "bad_token"  # wrong, used or expired link - ask the bot for a new one
LINK_EMAIL_TAKEN = "email_taken"  # the address belongs to another account or request
LINK_ALREADY = "already_linked"  # this account already has a website login


@dataclass
class LinkOutcome:
    status: str
    verify_token: Optional[str] = None  # set when status is LINK_OK: email it


def issue_link_token(session: Session, user_id: int) -> str:
    """
    (bot) A link that lets whoever opens it add a website login to this
    account. Sent only to the member's own Telegram chat, so holding it is
    proof of the account - like the Mini App's signed launch. Short-lived
    and single-use; asking again cancels the previous one.
    """
    raw = _issue_token(session, PURPOSE_LINK_TELEGRAM, LINK_LIFETIME, user_id=user_id)
    session.commit()
    return raw


def start_link(session: Session, raw_token: str, email: str, password: str, display_name: str) -> LinkOutcome:
    """
    The form opened from the bot's link. Nothing is set on the account yet:
    the address must prove itself first (verify_email), because it is what
    password reset will trust from now on.

    Told plainly when the address is taken: only someone holding a link from
    this account's own chat can ask, so it is not an open door for probing
    which addresses are registered.
    """
    email = normalize_email(email)
    token = _redeem_token(session, PURPOSE_LINK_TELEGRAM, raw_token)
    if token is None or token.user_id is None or not _user_still_allowed(session, token.user_id):
        session.rollback()
        return LinkOutcome(LINK_BAD_TOKEN)
    user_id = token.user_id

    if session.exec(select(User.hashed_password).where(User.id == user_id)).first():
        session.commit()  # the link is spent either way
        return LinkOutcome(LINK_ALREADY)
    if session.exec(select(User.id).where(User.email == email)).first() is not None:
        session.commit()
        return LinkOutcome(LINK_EMAIL_TAKEN)

    # One linking request per member: asking again with another address
    # replaces the earlier one.
    signup = session.exec(
        select(WebSignup).where(WebSignup.user_id == user_id, WebSignup.status == SIGNUP_LINKING)
    ).first()
    holder = session.exec(select(WebSignup).where(WebSignup.email == email)).first()
    if holder is not None and holder is not signup:
        if holder.status != SIGNUP_UNVERIFIED:
            session.commit()
            return LinkOutcome(LINK_EMAIL_TAKEN)
        # A stranger's unverified signup with this address proves nothing -
        # whoever opens the newest link from that inbox owns it. Same rule
        # as register(); its old link dies with it.
        _cancel_tokens(session, holder.id)
        if signup is None:
            signup = holder
        else:
            holder.email = f"released-{holder.id}@invalid"
            session.add(holder)
            session.flush()

    if signup is None:
        signup = WebSignup(email=email, password_hash="", display_name="", terms_accepted_at=None)
    signup.email = email
    signup.password_hash = hash_password(password)
    signup.display_name = display_name.strip()
    signup.status = SIGNUP_LINKING
    signup.user_id = user_id
    terms = session.exec(select(User.terms_accepted_at).where(User.id == user_id)).first()
    signup.terms_accepted_at = terms or naive_now()
    session.add(signup)
    session.flush()

    verify = _issue_token(
        session, PURPOSE_VERIFY_EMAIL, timedelta(hours=settings.web_verify_link_hours), signup_id=signup.id
    )
    session.commit()
    return LinkOutcome(LINK_OK, verify_token=verify)


def _cancel_tokens(session: Session, signup_id: int) -> None:
    for old in session.exec(
        select(AuthToken).where(AuthToken.signup_id == signup_id, AuthToken.used_at.is_(None))
    ).all():
        old.used_at = naive_now()
        session.add(old)


def _complete_link(session: Session, signup: WebSignup) -> bool:
    """
    The address proved itself: put it and the password on the member's own
    account. Re-checked here, not trusted from when the form was sent - the
    account may have been disabled, or have gained a login, since.
    """
    user_id = signup.user_id
    if user_id is None or not _user_still_allowed(session, user_id):
        return False
    if session.exec(select(User.hashed_password).where(User.id == user_id)).first():
        return False
    if session.exec(select(User.id).where(User.email == signup.email, User.id != user_id)).first() is not None:
        return False
    session.exec(
        update(User).where(User.id == user_id).values(email=signup.email, hashed_password=signup.password_hash)
    )
    signup.status = SIGNUP_APPROVED
    signup.decided_at = naive_now()
    logger.info("User %s added a website login", user_id)
    return True


def undo_link(session: Session, user_id: int) -> bool:
    """
    (bot) "That wasn't me" on the notice sent after a link. Removes the
    website login - address, password, every browser session - and frees
    the address. The Telegram account and all its data are untouched.
    """
    user = session.get(User, user_id)
    if user is None or user.hashed_password is None:
        return False
    user.email = None
    user.hashed_password = None
    session.add(user)
    end_all_sessions(session, user_id)
    signup_ids = select(WebSignup.id).where(WebSignup.user_id == user_id)
    session.exec(delete(AuthToken).where(AuthToken.signup_id.in_(signup_ids)))
    session.exec(delete(AuthToken).where(AuthToken.user_id == user_id))
    session.exec(delete(WebSignup).where(WebSignup.user_id == user_id))
    # A passkey added from that login is a way back in without the password.
    session.exec(delete(Passkey).where(Passkey.user_id == user_id))
    session.commit()
    logger.warning("User %s removed their website login ('that wasn't me')", user_id)
    audit.record(session, audit.WEB_LOGIN_UNDONE, user_id=user_id)
    return True


# --- from the website into the bot ------------------------------------------------

# Telegram passes /start a parameter of at most 64 characters from
# [A-Za-z0-9_-]; a token is 43 of those, so it fits with its prefix.
WEB_LINK_PREFIX = "w_"

WEB_LINK_OK = "ok"
WEB_LINK_BAD_TOKEN = "bad_token"
WEB_LINK_CHAT_TAKEN = "chat_taken"  # this Telegram already belongs to another account
WEB_LINK_ALREADY = "already"  # this account and this chat are already one


def telegram_link_token(session: Session, user_id: int) -> str:
    """
    (website) The /start parameter that tells the bot "this is the website
    member who pressed the button". Short-lived and single-use; the bot also
    asks before it joins anything, so a link sent to someone else can't
    quietly attach their Telegram to the sender's account.
    """
    raw = _issue_token(session, PURPOSE_LINK_WEB, LINK_LIFETIME, user_id=user_id)
    session.commit()
    return WEB_LINK_PREFIX + raw


def _web_link_token(session: Session, start_param: str, *, lock: bool = False) -> Optional[AuthToken]:
    if not start_param.startswith(WEB_LINK_PREFIX):
        return None
    return _valid_token(session, PURPOSE_LINK_WEB, start_param[len(WEB_LINK_PREFIX):], lock=lock)


def peek_web_link(session: Session, start_param: str) -> Optional[User]:
    """(bot) Whose account the link is for - to name it in the question - without using it up."""
    token = _web_link_token(session, start_param)
    if token is None or token.user_id is None or not _user_still_allowed(session, token.user_id):
        return None
    return session.get(User, token.user_id)


def accept_web_link(session: Session, start_param: str, chat_id: int) -> tuple[str, Optional[User]]:
    """(bot) The member said yes: this chat becomes the account's Telegram."""
    token = _web_link_token(session, start_param, lock=True)
    if token is None or token.user_id is None or not _user_still_allowed(session, token.user_id):
        return WEB_LINK_BAD_TOKEN, None
    user = session.get(User, token.user_id)

    owner = session.exec(select(User).where(User.telegram_chat_id == chat_id)).first()
    if owner is not None:
        return (WEB_LINK_ALREADY if owner.id == user.id else WEB_LINK_CHAT_TAKEN), owner
    if user.telegram_chat_id is not None:
        # The account already has another Telegram. Moving it is a bigger
        # decision than a button should make.
        return WEB_LINK_CHAT_TAKEN, None

    token.used_at = naive_now()
    user.telegram_chat_id = chat_id
    session.add(token)
    session.add(user)
    session.commit()
    session.refresh(user)
    logger.info("User %s connected Telegram from the website", user.id)
    audit.record(session, audit.TELEGRAM_LINKED, user_id=user.id)
    return WEB_LINK_OK, user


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
    if signup is not None and signup.status in (SIGNUP_UNVERIFIED, SIGNUP_PENDING, SIGNUP_LINKING):
        if verify_password_or_dummy(password, signup.password_hash):
            return LOGIN_PENDING, None
        return LOGIN_FAILED, None

    verify_password_or_dummy(password, None)
    return LOGIN_FAILED, None


def user_id_for_email(session: Session, email: str) -> Optional[int]:
    """Whose account a failed login was aimed at - for the security log only."""
    return session.exec(select(User.id).where(User.email == normalize_email(email))).first()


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

    The row is locked while it is traded, so two holders arriving at the same
    instant are told apart too: one is traded, the other is the replay. The
    website's own tabs take turns (navigator.locks in frontend/src/api.ts),
    so an honest browser never looks like that.
    """
    hashed = hash_secret_token(raw)
    now = naive_now()

    def held(condition) -> Optional[WebSession]:
        query = select(WebSession).where(condition).with_for_update().execution_options(populate_existing=True)
        return session.exec(query).first()

    web_session = held(WebSession.refresh_hash == hashed)
    if web_session is None:
        replayed = held(WebSession.previous_refresh_hash == hashed)
        if replayed is not None and replayed.revoked_at is None:
            logger.warning("Refresh token reuse on web session %s - revoking it", replayed.id)
            replayed.revoked_at = now
            session.add(replayed)
            session.commit()
            audit.record(session, audit.SESSION_REUSE, user_id=replayed.user_id, detail={"session": replayed.id})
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
    """Also with the token before the current one: another tab may have refreshed a moment ago."""
    hashed = hash_secret_token(raw)
    web_session = session.exec(
        select(WebSession).where(or_(WebSession.refresh_hash == hashed, WebSession.previous_refresh_hash == hashed))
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
    end_all_sessions(session, user_id)  # commits: the link, the password and the sessions, together
    return user_id


# --- cleaning up ---------------------------------------------------------------

# How long a dead row is kept: enough to look into something odd that
# happened last week, and no longer than that is good for.
KEEP_DEAD = timedelta(days=30)


def prune(session: Session) -> int:
    """
    (worker, nightly) Deletes links and sessions that stopped working more
    than KEEP_DEAD ago, and signups whose address was never verified: they
    hold a stranger's email, and an unfinished link would keep the address
    from its real owner. Decided and waiting requests stay.
    """
    old = naive_now() - KEEP_DEAD
    waiting_on_a_link = select(AuthToken.signup_id).where(AuthToken.signup_id.is_not(None))
    removed = 0
    for statement in (
        delete(AuthToken).where(AuthToken.expires_at < old),
        delete(WebSession).where(or_(WebSession.expires_at < old, WebSession.revoked_at < old)),
        delete(WebSignup).where(
            WebSignup.status.in_([SIGNUP_UNVERIFIED, SIGNUP_LINKING]),
            WebSignup.requested_at < old,
            WebSignup.id.not_in(waiting_on_a_link),
        ),
        # A sealed Garmin token the worker never picked up.
        delete(GarminTokenHandoff).where(GarminTokenHandoff.created_at < old),
    ):
        removed += session.exec(statement).rowcount or 0
    session.commit()
    return removed
