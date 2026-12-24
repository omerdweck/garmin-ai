"""
Phone notifications for the installed website (Web Push).

A browser that agreed to notifications gave us an address at its push
service (Google's for Chrome on Android, Apple's for an iPhone home-screen
app, Mozilla's for Firefox) and two keys. We encrypt the message with those
keys, sign the request with this server's VAPID key, and the push service
wakes the phone - our server never holds a connection open, so a thousand
subscribed phones cost nothing until there is something to say.

Everything here is best effort and never raises: a notification that
can't be pushed is still in the app's notifications screen, and a failed
push must never make a task retry. The caller learns how many devices took it,
and uses Telegram when none did (services/delivery.py).
"""

import html
import json
import logging
import re
from typing import Optional
from urllib.parse import urlencode

from sqlmodel import Session, col, delete, select

from app.core.config import settings
from app.models.push_subscription import PushSubscription
from app.models.web_auth import naive_now

logger = logging.getLogger(__name__)

TITLE = "Garmin Assistant"
BODY_LIMIT = 180
# Gone for good: the user turned notifications off, uninstalled, or the
# subscription expired. The row is useless from here on.
GONE = {404, 410}
TTL_SECONDS = 12 * 3600  # a summary that waits more than half a day is stale

_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t]+")


def enabled() -> bool:
    return bool(settings.vapid_public_key and settings.vapid_private_key and settings.vapid_subject)


def plain_text(text: str) -> str:
    """The Telegram HTML message as a notification line: no tags, entities decoded, cut short."""
    body = html.unescape(_TAG.sub("", text))
    body = "\n".join(_SPACES.sub(" ", line).strip() for line in body.splitlines())
    body = re.sub(r"\n{2,}", "\n", body).strip()
    if len(body) > BODY_LIMIT:
        body = body[: BODY_LIMIT - 1].rstrip() + "…"
    return body


def url_for(link: Optional[dict]) -> str:
    """Where tapping the notification opens the app - the same places the bell links to."""
    if link and link.get("type") == "admin":
        return "/?" + urlencode({"admin": link.get("section") or "overview"})
    if link and link.get("type") == "activity" and link.get("id"):
        return f"/?activity={int(link['id'])}"
    # {"type": "coach"} falls through: the notification itself leads on to the coach.
    if link and link.get("type") == "tab" and link.get("tab"):
        query = {"tab": link["tab"]}
        if link.get("focus"):
            query["focus"] = link["focus"]
        return "/?" + urlencode(query)
    return "/?open=notifications"


def payload(text: str, link: Optional[dict], tag: Optional[str] = None) -> dict:
    return {"title": TITLE, "body": plain_text(text), "url": url_for(link), "tag": tag}


def _send_one(sub: PushSubscription, data: dict) -> Optional[int]:
    """Sends one push. Returns the push service's status when it refused, None on success."""
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
            data=json.dumps(data, ensure_ascii=False),
            vapid_private_key=settings.vapid_private_key,
            vapid_claims={"sub": settings.vapid_subject},
            ttl=TTL_SECONDS,
            timeout=10,
        )
        return None
    except WebPushException as exc:
        return exc.response.status_code if exc.response is not None else 0


def has_device(session: Session, user_id: int) -> bool:
    """Whether the user turned notifications on in the app, on any device."""
    if not enabled():
        return False
    return session.exec(select(PushSubscription.id).where(PushSubscription.user_id == user_id).limit(1)).first() is not None


def send_to_user(session: Session, user_id: int, text: str, link: Optional[dict] = None,
                 tag: Optional[str] = None) -> int:
    """Pushes to every device the user subscribed. Returns how many accepted. Never raises."""
    if not enabled():
        return 0
    try:
        subs = session.exec(select(PushSubscription).where(PushSubscription.user_id == user_id)).all()
        if not subs:
            return 0
        data = payload(text, link, tag)
        sent, gone = 0, []
        for sub in subs:
            status = _send_one(sub, data)
            if status is None:
                sent += 1
                sub.last_sent_at = naive_now()
                session.add(sub)
            elif status in GONE:
                gone.append(sub.id)
            else:
                logger.warning("Push to user %s refused with status %s", user_id, status)
        if gone:
            session.exec(delete(PushSubscription).where(col(PushSubscription.id).in_(gone)))
        session.commit()
        return sent
    except Exception:
        session.rollback()
        logger.exception("Push to user %s failed", user_id)
        return 0


# --- subscriptions (the website's endpoints) -------------------------------


def subscribe(session: Session, user_id: int, endpoint: str, p256dh: str, auth: str,
              user_agent: Optional[str]) -> None:
    """
    Records this browser for this user. A browser has one endpoint, so one
    that is already known moves to whoever is logged in now - on a shared
    computer, the last person to turn notifications on gets them, never both.
    """
    existing = session.exec(select(PushSubscription).where(PushSubscription.endpoint == endpoint)).first()
    if existing:
        existing.user_id, existing.p256dh, existing.auth = user_id, p256dh, auth
        existing.user_agent = (user_agent or "")[:200] or None
        session.add(existing)
    else:
        session.add(PushSubscription(user_id=user_id, endpoint=endpoint, p256dh=p256dh, auth=auth,
                                     user_agent=(user_agent or "")[:200] or None))
    session.commit()


def unsubscribe(session: Session, user_id: int, endpoint: str) -> None:
    """Forgets this browser - only if it is this user's (one user can't turn off another's)."""
    session.exec(delete(PushSubscription).where(
        PushSubscription.endpoint == endpoint, PushSubscription.user_id == user_id))
    session.commit()

