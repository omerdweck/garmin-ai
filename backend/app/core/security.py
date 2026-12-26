"""
Password hashing and JWT helpers. Password hashing uses bcrypt (via
passlib) - a deliberately slow algorithm with a built-in salt, so that
even a DB leak doesn't expose actual passwords. JWTs are how a logged-in
user proves their identity on later requests without the server having
to remember any session state: the token is signed with secret_key, so
the server can verify it wasn't tampered with just by checking the
signature, with no DB lookup needed.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from passlib.context import CryptContext

from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(plain_password: str) -> str:
    return pwd_context.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if "\x00" in plain_password:
        # bcrypt refuses these with an exception. No stored password has one
        # (password_problem), so it is simply wrong - and takes as long.
        pwd_context.dummy_verify()
        return False
    return pwd_context.verify(plain_password, hashed_password)


def create_access_token(user_id: int) -> str:
    """Builds a signed JWT whose payload identifies the user and expires after settings.access_token_expire_minutes."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    # "sub" (subject) is the standard JWT claim name for "who this token is about" (RFC 7519)
    payload = {"sub": str(user_id), "exp": expire}
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> Optional[int]:
    """Verifies a JWT's signature and expiry. Returns the user id if valid, None if invalid/expired/tampered."""
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
        return int(payload["sub"])
    except jwt.PyJWTError:
        return None


# The Mini App's tokens carry an audience claim and the website's don't.
# PyJWT rejects a token with an "aud" when no audience is expected, and one
# without it when an audience is required - so a website token cannot open
# the Mini App's API and a Mini App token cannot open the website's, even
# though both are signed with the same secret_key.
MINIAPP_AUDIENCE = "miniapp"


def create_miniapp_token(user_id: int) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.miniapp_token_minutes)
    payload = {"sub": str(user_id), "exp": expire, "aud": MINIAPP_AUDIENCE}
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def decode_miniapp_token(token: str) -> Optional[int]:
    """The user id from a valid, unexpired Mini App token; None for anything else."""
    try:
        payload = jwt.decode(
            token, settings.secret_key, algorithms=[settings.jwt_algorithm], audience=MINIAPP_AUDIENCE
        )
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


def generate_verification_token() -> str:
    """
    Generates a random, single-use token for one-off actions like email
    verification (as opposed to create_access_token, which is for a
    reusable, stateless session token). Uses `secrets`, not `random`:
    `random` is a predictable pseudo-random generator meant for
    simulations/games, not for anything security-sensitive - `secrets`
    is built specifically to be unguessable.
    """
    return secrets.token_urlsafe(32)


# --- the website -------------------------------------------------------------

# A third audience, for the same reason as the Mini App's: a website token
# cannot be replayed against anything else signed with secret_key, and the
# old /auth/login tokens (no audience) cannot open the website.
WEB_AUDIENCE = "web"

# bcrypt reads only the first 72 bytes of a password. Longer ones are
# refused rather than silently cut, so two different long passwords can
# never be the same password. 72 bytes is 72 English letters but only 36
# Hebrew ones, which is why the limit is in bytes.
PASSWORD_MIN_CHARS = 10
PASSWORD_MAX_BYTES = 72


def password_problem(password: str) -> Optional[str]:
    """None for an acceptable password, otherwise what is wrong with it (Hebrew, for the page)."""
    if len(password) < PASSWORD_MIN_CHARS:
        return f"הסיסמה צריכה להיות לפחות {PASSWORD_MIN_CHARS} תווים"
    if len(password.encode("utf-8")) > PASSWORD_MAX_BYTES:
        return "הסיסמה ארוכה מדי"
    if "\x00" in password:
        return "הסיסמה מכילה תו שאי אפשר להשתמש בו"
    return None


# Checked against when the email is unknown, so "no such account" takes as
# long as "wrong password" and response time doesn't reveal who is registered.
_DUMMY_HASH = pwd_context.hash("not-a-real-password-just-for-timing")


def verify_password_or_dummy(plain_password: str, hashed_password: Optional[str]) -> bool:
    if hashed_password is None:
        verify_password(plain_password, _DUMMY_HASH)
        return False
    return verify_password(plain_password, hashed_password)


def create_web_token(user_id: int, session_id: int) -> str:
    """
    The website's short-lived access token. Carries the session id so a
    revoked session is refused at once, not when the token runs out.
    """
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.web_access_token_minutes)
    payload = {"sub": str(user_id), "sid": session_id, "exp": expire, "aud": WEB_AUDIENCE}
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)


def decode_web_token(token: str) -> Optional[tuple[int, int]]:
    """(user id, session id) from a valid, unexpired website token; None for anything else."""
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm], audience=WEB_AUDIENCE)
        return int(payload["sub"]), int(payload["sid"])
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None


def new_secret_token() -> str:
    """For links and refresh tokens: 256 random bits, safe in a URL."""
    return secrets.token_urlsafe(32)


def hash_secret_token(token: str) -> str:
    """
    What the database keeps instead of the token. SHA-256, not bcrypt: the
    token is 256 random bits, so there is nothing to brute-force and no
    need for a slow hash - and a fast one can be looked up by equality.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
