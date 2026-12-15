"""
Passkeys on the website (WebAuthn): registering one while logged in, and
logging in with one instead of the email and password.

Each ceremony is two requests. The first hands the browser a one-time
challenge, kept in Redis for CHALLENGE_SECONDS under a random flow id; the
second sends back what the device signed, and the challenge is taken (read
and deleted at once), so a signed answer can be used only once. The
signature checks themselves are py_webauthn's.

Login is "usernameless": the browser shows the passkeys it holds for this
site and the member picks one; the credential id it returns names the
account. Nothing is said about whether an address has an account.
"""

import json
import logging
import secrets
from typing import Optional
from urllib.parse import urlsplit

from sqlmodel import Session, select
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.core.config import settings
from app.models.passkey import Passkey
from app.models.user import User
from app.models.web_auth import naive_now
from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

CHALLENGE_SECONDS = 5 * 60
MAX_PASSKEYS = 10
RP_NAME = "המאמן האישי"


class PasskeyError(ValueError):
    """A refused ceremony, in words for the member."""


def rp_id() -> str:
    return settings.webauthn_rp_id or (urlsplit(settings.miniapp_url).hostname or "localhost")


def origins() -> list[str]:
    if settings.webauthn_origins:
        return [o.strip() for o in settings.webauthn_origins.split(",") if o.strip()]
    parts = urlsplit(settings.miniapp_url)
    return [f"{parts.scheme}://{parts.netloc}"] if parts.netloc else ["https://" + rp_id()]


def _keep(kind: str, data: dict) -> str:
    flow = secrets.token_urlsafe(24)
    _redis().set(f"passkey:{kind}:{flow}", json.dumps(data), ex=CHALLENGE_SECONDS)
    return flow


def _take(kind: str, flow: str) -> Optional[dict]:
    if not flow or len(flow) > 64:
        return None
    raw = _redis().getdel(f"passkey:{kind}:{flow}")
    return json.loads(raw) if raw else None


def _user_handle(user_id: int) -> bytes:
    # Not secret, but not the bare row number either: a passkey on a shared
    # device shows nothing that counts the site's members.
    return f"garmin-ai:{user_id}".encode()


def name_from_agent(user_agent: Optional[str]) -> str:
    """A recognisable name for the list - the device and browser, roughly."""
    agent = user_agent or ""
    device = next((d for d, k in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                  ("Mac", "Macintosh"), ("Windows", "Windows"), ("Linux", "Linux")) if k in agent), "")
    browser = next((b for b, k in (("Edge", "Edg/"), ("Firefox", "Firefox/"), ("Chrome", "Chrome/"),
                                   ("Safari", "Safari/")) if k in agent), "")
    label = " · ".join(x for x in (device, browser) if x)
    return label[:60] or "מפתח גישה"


# --- registering, while logged in ---------------------------------------------


def registration_options(session: Session, user_id: int) -> tuple[str, dict]:
    existing = list(session.exec(select(Passkey.credential_id).where(Passkey.user_id == user_id)))
    if len(existing) >= MAX_PASSKEYS:
        raise PasskeyError(f"אפשר לשמור עד {MAX_PASSKEYS} מפתחות גישה. מחק אחד ישן קודם.")
    email = session.exec(select(User.email).where(User.id == user_id)).one()
    if not email:
        # A passkey is a second key to the website login, not a way to make one.
        raise PasskeyError("קודם צריך כניסה לאתר עם מייל וסיסמה.")
    options = generate_registration_options(
        rp_id=rp_id(),
        rp_name=RP_NAME,
        user_id=_user_handle(user_id),
        user_name=email,
        user_display_name=email,
        # A discoverable credential: what makes a login without typing the
        # address possible. The device must check it is its owner.
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        # The same device twice would only clutter the list.
        exclude_credentials=[PublicKeyCredentialDescriptor(id=c) for c in existing],
    )
    flow = _keep("reg", {"user": user_id, "challenge": options.challenge.hex()})
    return flow, json.loads(options_to_json(options))


def register(session: Session, user_id: int, flow: str, credential: dict, user_agent: Optional[str]) -> Passkey:
    state = _take("reg", flow)
    if state is None or state["user"] != user_id:
        raise PasskeyError("עבר יותר מדי זמן. נסה שוב.")
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=bytes.fromhex(state["challenge"]),
            expected_rp_id=rp_id(),
            expected_origin=origins(),
            require_user_verification=True,
        )
    except (InvalidRegistrationResponse, ValueError, KeyError, TypeError) as exc:
        logger.info("Passkey registration refused for user %s: %s", user_id, exc)
        raise PasskeyError("המכשיר לא אישר את מפתח הגישה. נסה שוב.")
    if session.exec(select(Passkey.id).where(Passkey.credential_id == verified.credential_id)).first():
        raise PasskeyError("מפתח הגישה הזה כבר שמור.")
    passkey = Passkey(
        user_id=user_id,
        credential_id=verified.credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        name=name_from_agent(user_agent),
    )
    session.add(passkey)
    session.commit()
    session.refresh(passkey)
    return passkey


def listing(session: Session, user_id: int) -> list[dict]:
    rows = session.exec(select(Passkey).where(Passkey.user_id == user_id).order_by(Passkey.id)).all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "created_at": p.created_at.isoformat() + "Z",
            "last_used_at": p.last_used_at.isoformat() + "Z" if p.last_used_at else None,
        }
        for p in rows
    ]


def remove(session: Session, user_id: int, passkey_id: int) -> bool:
    passkey = session.get(Passkey, passkey_id)
    if passkey is None or passkey.user_id != user_id:
        return False
    session.delete(passkey)
    session.commit()
    return True


# --- logging in ---------------------------------------------------------------


def login_options() -> tuple[str, dict]:
    options = generate_authentication_options(
        rp_id=rp_id(), user_verification=UserVerificationRequirement.REQUIRED
    )
    flow = _keep("auth", {"challenge": options.challenge.hex()})
    return flow, json.loads(options_to_json(options))


def log_in(session: Session, flow: str, credential: dict) -> int:
    """The user id the passkey belongs to, or PasskeyError."""
    state = _take("auth", flow)
    if state is None:
        raise PasskeyError("עבר יותר מדי זמן. נסה שוב.")
    try:
        credential_id = base64url_to_bytes(credential["rawId"])
    except (KeyError, TypeError, ValueError):
        raise PasskeyError("מפתח הגישה לא זוהה.")
    passkey = session.exec(select(Passkey).where(Passkey.credential_id == credential_id)).first()
    if passkey is None:
        raise PasskeyError("מפתח הגישה הזה לא שמור אצלנו. אולי הוא נמחק - היכנס עם הסיסמה.")
    active = session.exec(select(User.is_active).where(User.id == passkey.user_id)).first()
    if not active:
        raise PasskeyError("מפתח הגישה לא זוהה.")
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=bytes.fromhex(state["challenge"]),
            expected_rp_id=rp_id(),
            expected_origin=origins(),
            credential_public_key=passkey.public_key,
            credential_current_sign_count=passkey.sign_count,
            require_user_verification=True,
        )
    except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError) as exc:
        logger.info("Passkey login refused for passkey %s: %s", passkey.id, exc)
        raise PasskeyError("המכשיר לא אישר את הכניסה. נסה שוב.")
    passkey.sign_count = verified.new_sign_count
    passkey.last_used_at = naive_now()
    session.add(passkey)
    session.commit()
    return passkey.user_id
