"""
The system-wide monthly ceiling on scheduled and proactive AI work.

Per-user quotas (usage_limits.py) protect against one person chatting too
much. They cannot protect against the system itself: summaries and coach
messages are sent by the scheduler, so a bug that fires them in a loop would
spend without any user doing anything. This is the guard for that.

Conversations are deliberately not stopped here - they already have their
own per-user ceilings, and a user mid-conversation should not hit a wall
because of a background job.
"""

import logging
from datetime import datetime, timezone

from sqlmodel import Session, func, select

from app.core import clock
from app.core.config import settings
from app.models.usage_event import UsageEvent

logger = logging.getLogger(__name__)


def _month_start_utc() -> datetime:
    local = clock.now_local()
    start_local = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start_local.astimezone(timezone.utc)


def system_cost_this_month(session: Session) -> float:
    total = session.exec(
        select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
            UsageEvent.created_at >= _month_start_utc()
        )
    ).one()
    return float(total or 0.0)


def budget_exhausted(session: Session) -> bool:
    # The owner learns from the dashboard: the app health check opens an
    # incident while the budget is used up (services/health.py).
    return system_cost_this_month(session) >= settings.ai_monthly_budget_usd
