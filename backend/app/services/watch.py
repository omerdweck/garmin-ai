"""
Linking a watch to a member, and knowing which watch is asking.

Pairing follows the "device flow" televisions use, because nobody should type
a password on a watch:

  1. The watch asks to pair and gets a long secret and a six-digit code. It
     shows the code and keeps the secret.
  2. The member, logged in on the website or in the Mini App, types the code.
  3. The watch, asking every few seconds, learns that it is linked. From then
     on the secret is its access token.

The secret never appears on screen and the code alone gives access to
nothing: it only says which waiting watch to attach to the account that typed
it. Until step 2 everything lives in Redis and expires by itself.

Runs in the public process as web_rw. The two questions the worker asks
(expects_morning, alerted_today) are at the bottom.
"""

import hashlib
import json
import logging
import re
import secrets
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, col, select, update

from app.core import clock
from app.models.watch_device import WatchDevice
from app.models.web_auth import naive_now
from app.services import audit
from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

PAIR_TTL_SECONDS = 10 * 60
POLL_SECONDS = 5
MAX_WATCHES = 5
# last_used_at is for the member's list; a write per request would be waste.
TOUCH_EVERY = timedelta(hours=1)
# How long the phone waits for the watch to deliver the morning alert first.
ALERT_HEAD_START_SECONDS = 20 * 60
MORNING_ENDS_HOUR = 12

_CODE_KEY = "watch-pair:code:{}"
_WAITING_KEY = "watch-pair:waiting:{}"


class PairingError(Exception):
    """Shown to the member as is."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(name: Optional[str]) -> str:
    # Whatever the caller sent, shown on the settings page: letters and a few marks only.
    return re.sub(r"[^\w \-./()®]", "", name or "").strip()[:60] or "Garmin"


# --- pairing ---------------------------------------------------------------------


def start_pairing(name: Optional[str]) -> dict:
    token = secrets.token_urlsafe(32)
    client = _redis()
    value = json.dumps({"hash": _hash(token), "name": clean_name(name)})
    for _ in range(20):
        code = f"{secrets.randbelow(1_000_000):06d}"
        if client.set(_CODE_KEY.format(code), value, nx=True, ex=PAIR_TTL_SECONDS):
            break
    else:
        raise PairingError("אי אפשר לחבר שעון כרגע. נסה שוב בעוד כמה דקות.")
    client.set(_WAITING_KEY.format(_hash(token)), code, ex=PAIR_TTL_SECONDS)
    return {"token": token, "code": code, "expires_in": PAIR_TTL_SECONDS, "every": POLL_SECONDS}


def pairing_state(session: Session, token: str) -> str:
    """"ok", "pending" or "expired". Asking again after "ok" answers "ok" again: a lost reply costs nothing."""
    if find(session, token) is not None:
        return "ok"
    return "pending" if _redis().exists(_WAITING_KEY.format(_hash(token))) else "expired"


def confirm(session: Session, user_id: int, code: str) -> dict:
    code = re.sub(r"\D", "", code or "")
    # Read and removed in one step: a code links one watch, once.
    raw = _redis().getdel(_CODE_KEY.format(code)) if len(code) == 6 else None
    if raw is None:
        raise PairingError("הקוד לא נמצא או שפג תוקפו. אפשר לבקש קוד חדש בשעון.")
    pending = json.loads(raw)
    if len(devices(session, user_id)) >= MAX_WATCHES:
        raise PairingError(f"אפשר לחבר עד {MAX_WATCHES} שעונים. צריך לנתק אחד קודם.")
    row = WatchDevice(user_id=user_id, token_hash=pending["hash"], name=pending["name"])
    session.add(row)
    session.commit()
    _redis().delete(_WAITING_KEY.format(pending["hash"]))
    audit.record(session, audit.WATCH_PAIRED, user_id=user_id, detail={"name": pending["name"]})
    return {"name": pending["name"]}


def devices(session: Session, user_id: int) -> list[dict]:
    rows = session.exec(
        select(WatchDevice)
        .where(WatchDevice.user_id == user_id, col(WatchDevice.revoked_at).is_(None))
        .order_by(col(WatchDevice.id))
    ).all()
    return [
        {"id": r.id, "name": r.name, "created_at": r.created_at.isoformat(), "last_used_at": r.last_used_at.isoformat()}
        for r in rows
    ]


def revoke(session: Session, user_id: int, device_id: int) -> bool:
    row = session.exec(
        select(WatchDevice).where(
            WatchDevice.id == device_id, WatchDevice.user_id == user_id, col(WatchDevice.revoked_at).is_(None)
        )
    ).first()
    if row is None:
        return False
    row.revoked_at = naive_now()
    session.add(row)
    session.commit()
    audit.record(session, audit.WATCH_REMOVED, user_id=user_id)
    return True


# --- a request from a watch ----------------------------------------------------------


def find(session: Session, token: str) -> Optional[WatchDevice]:
    return session.exec(
        select(WatchDevice).where(WatchDevice.token_hash == _hash(token), col(WatchDevice.revoked_at).is_(None))
    ).first()


def touch(session: Session, device: WatchDevice) -> None:
    now = naive_now()
    if now - device.last_used_at >= TOUCH_EVERY:
        device.last_used_at = now
        session.add(device)
        session.commit()
        session.refresh(device)


def mark_morning(session: Session, device_id: int, alerted: bool) -> None:
    today = clock.today()
    values = {"last_morning_on": today, **({"last_alert_on": today} if alerted else {})}
    session.exec(update(WatchDevice).where(col(WatchDevice.id) == device_id).values(**values))
    session.commit()


# --- asked by the worker -----------------------------------------------------------------


def expects_morning(session: Session, user_id: int) -> bool:
    """Is a watch of theirs likely to show this morning's news within minutes?"""
    if clock.now_local().hour >= MORNING_ENDS_HOUR:
        return False
    return session.exec(
        select(WatchDevice.id).where(
            WatchDevice.user_id == user_id,
            col(WatchDevice.revoked_at).is_(None),
            col(WatchDevice.last_morning_on) >= clock.today() - timedelta(days=1),
        )
    ).first() is not None


def alerted_today(session: Session, user_id: int) -> bool:
    return session.exec(
        select(WatchDevice.id).where(
            WatchDevice.user_id == user_id,
            col(WatchDevice.revoked_at).is_(None),
            WatchDevice.last_alert_on == clock.today(),
        )
    ).first() is not None
