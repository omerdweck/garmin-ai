"""
The app's own health check, every 15 minutes in the worker: problems that
only the application can see, kept as incidents for the owner's dashboard
(services/incidents.py; critical ones also reach the admins' phones).

  - Garmin syncs that stopped: a linked, active account not synced for
    STALE_SYNC_HOURS (two scheduled syncs a day, so this is two missed).
  - A backed-up queue: tasks piling up faster than the workers take them.
  - The monthly AI budget used up: summaries and proactive messages stop.

It also leaves a heartbeat in Redis. The server's own script
(scripts/healthcheck.sh) watches that heartbeat, so a dead worker or beat -
which would silence this check too - is still noticed from outside.

Each problem has a stable key, so a lasting one stays one incident.
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlmodel import Session, select

from app.celery_app import CHAT_QUEUE, COACH_QUEUE
from app.models.garmin_account import GarminAccount
from app.models.incident import CRITICAL
from app.models.user import User
from app.services.incidents import Problem

logger = logging.getLogger(__name__)

STALE_SYNC_HOURS = 30
QUEUE_LIMITS = {"celery": 100, COACH_QUEUE: 20, CHAT_QUEUE: 20}

HEARTBEAT_KEY = "health:heartbeat"
HEARTBEAT_TTL = 2 * 3600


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


def budget_used_up(session: Session) -> list[Problem]:
    from app.core.config import settings
    from app.services.ai_budget import system_cost_this_month

    spent = system_cost_this_month(session)
    if spent < settings.ai_monthly_budget_usd:
        return []
    return [Problem(
        "ai_budget",
        f"💸 תקציב ה־AI החודשי נוצל ({spent:.2f}$ מתוך {settings.ai_monthly_budget_usd:.0f}$). "
        "סיכומים והודעות יזומות נעצרו עד תחילת החודש. להגדלה: AI_MONTHLY_BUDGET_USD ב־.env.",
        CRITICAL,
    )]


def run(
    session: Session,
    redis,
    now_epoch: float | None = None,
    notify: Optional[Callable[[str], object]] = None,
) -> list[str]:
    """Check, beat, and update the app's incidents. Returns the texts pushed."""
    from app.services import incidents

    now_epoch = time.time() if now_epoch is None else now_epoch
    now = datetime.fromtimestamp(now_epoch, timezone.utc)
    redis.set(HEARTBEAT_KEY, int(now_epoch), ex=HEARTBEAT_TTL)
    problems = stale_syncs(session, now) + backed_up_queues(redis) + budget_used_up(session)
    return incidents.sync(session, "app", problems, now=now, notify=notify)


def _aware(stamp: datetime) -> datetime:
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
