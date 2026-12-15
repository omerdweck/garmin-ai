"""
The app's own health check, every 15 minutes in the worker: problems that
only the application can see, reported to the owner in Telegram.

  - Garmin syncs that stopped: a linked, active account not synced for
    STALE_SYNC_HOURS (two scheduled syncs a day, so this is two missed).
  - A backed-up queue: tasks piling up faster than the workers take them.

It also leaves a heartbeat in Redis. The server's own script
(scripts/healthcheck.sh) watches that heartbeat, so a dead worker or beat -
which would silence this check too - is still noticed from outside.

Each problem has a stable key. A new one is sent at once, one that persists
is repeated every REPEAT_HOURS, and one that clears sends "resolved". The
state lives in Redis, so a restart doesn't repeat every open alert.
"""

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlmodel import Session, select

from app.celery_app import COACH_QUEUE
from app.models.garmin_account import GarminAccount
from app.models.user import User

logger = logging.getLogger(__name__)

STALE_SYNC_HOURS = 30
QUEUE_LIMITS = {"celery": 100, COACH_QUEUE: 20}
REPEAT_HOURS = 12

HEARTBEAT_KEY = "health:heartbeat"
HEARTBEAT_TTL = 2 * 3600
STATE_KEY = "health:alerts"


@dataclass(frozen=True)
class Problem:
    key: str
    text: str


def stale_syncs(session: Session, now: datetime) -> list[Problem]:
    cutoff = now - timedelta(hours=STALE_SYNC_HOURS)
    active = (
        select(GarminAccount)
        .join(User, User.id == GarminAccount.user_id)
        .where(User.is_active, GarminAccount.disconnected_at.is_(None))
    )
    accounts = list(session.exec(active))
    stale = [
        a for a in accounts
        # A fresh link has no sync yet: judge it by when it was linked.
        if _aware(a.last_sync_at or a.linked_at) < cutoff
    ]
    if not stale:
        return []
    errors = sorted({(a.last_sync_error or "")[:80] for a in stale if a.last_sync_error})
    detail = f"\nשגיאה אחרונה: {errors[0]}" if errors else ""
    ids = ", ".join(f"#{a.user_id}" for a in stale[:10])
    return [Problem(
        "stale_sync",
        f"⚠️ סנכרון Garmin לא הצליח מעל {STALE_SYNC_HOURS} שעות אצל {len(stale)} מתוך {len(accounts)} משתמשים ({ids}).{detail}",
    )]


def backed_up_queues(redis) -> list[Problem]:
    problems = []
    for queue, limit in QUEUE_LIMITS.items():
        waiting = redis.llen(queue)
        if waiting > limit:
            problems.append(Problem(f"queue:{queue}", f"⚠️ התור {queue} עמוס: {waiting} משימות ממתינות (סף {limit})."))
    return problems


def run(session: Session, redis, send: Callable[[str], None], now_epoch: float | None = None) -> list[str]:
    """Check, beat, and send what changed. Returns the texts sent."""
    now_epoch = time.time() if now_epoch is None else now_epoch
    now = datetime.fromtimestamp(now_epoch, timezone.utc)
    redis.set(HEARTBEAT_KEY, int(now_epoch), ex=HEARTBEAT_TTL)

    problems = stale_syncs(session, now) + backed_up_queues(redis)
    state = {k.decode(): json.loads(v) for k, v in redis.hgetall(STATE_KEY).items()}
    sent = []

    def deliver(text: str) -> bool:
        try:
            send(text)
        except Exception:  # noqa: BLE001 - a failed alert must not stop the others
            logger.warning("Could not send health alert", exc_info=True)
            return False
        sent.append(text)
        return True

    current = {p.key for p in problems}
    for p in problems:
        seen = state.get(p.key)
        if seen is None or now_epoch - seen["sent"] >= REPEAT_HOURS * 3600:
            prefix = "" if seen is None else "🔁 עדיין: "
            if deliver(prefix + p.text):
                redis.hset(STATE_KEY, p.key, json.dumps({"since": seen["since"] if seen else now_epoch, "sent": now_epoch}))

    for key, seen in state.items():
        if key not in current:
            minutes = int((now_epoch - seen["since"]) // 60)
            if deliver(f"✅ נפתר: {_LABELS.get(key.split(':')[0], key)} (אחרי {minutes} דקות)."):
                redis.hdel(STATE_KEY, key)
    return sent


_LABELS = {"stale_sync": "סנכרון Garmin", "queue": "עומס בתור"}


def _aware(stamp: datetime) -> datetime:
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
