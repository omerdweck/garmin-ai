"""
Per-user ceilings on Claude usage, and the reporting built on the same data.

Checked *before* the API call, never after: a limit enforced afterwards has
already spent the money it exists to protect.

One ceiling: what the user's calls cost this calendar month, in USD. It used
to sit next to a daily message count, but a count treats a short question and
a long, tool-heavy conversation as the same thing, and cost is what matters.

Two things stop at it: questions to the coach (check_quota), and the summaries
and coach messages the scheduler sends (limit_reached) - without the second, a
bug that fires them in a loop would spend without the user doing anything.
There is no ceiling on everyone together, so one member's use never stops
another's messages. The quick-lookup buttons read the database and make no API
call, so throttling them would punish the cheapest thing a user can do.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, func, select

from app.core.config import settings
from app.models.usage_event import UsageEvent
from app.models.user import User

logger = logging.getLogger(__name__)


# The most the owner can give one user, in USD a month: a guard against a typo.
MAX_LIMIT_USD = 100.0


class QuotaExceeded(Exception):
    """Raised when a user has hit a ceiling. `message` is user-facing Hebrew."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def cost_this_month(session: Session, user_id: int) -> float:
    """
    Total USD this calendar month, across every kind of call.

    This includes the daily summary: the point of a cost ceiling is protecting
    the credit balance, and money spent on a user's behalf is still money spent.
    """
    total = session.exec(
        select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
            UsageEvent.user_id == user_id,
            UsageEvent.created_at >= _month_start(datetime.now(timezone.utc)),
        )
    ).one()
    return float(total or 0.0)


def monthly_limit(user: User) -> float:
    """This user's monthly ceiling in USD: their own if the owner set one, else the default."""
    if user.monthly_cost_limit_usd is not None:
        return user.monthly_cost_limit_usd
    return settings.member_monthly_limit_usd


def limit_reached(session: Session, user: User) -> bool:
    """
    Whether this user's scheduled and proactive AI messages should stop.

    A user blocked from the coach (0) still gets them, up to the default.
    """
    limit = monthly_limit(user) or settings.member_monthly_limit_usd
    return cost_this_month(session, user.id) >= limit


def check_quota(session: Session, user: User) -> None:
    """
    Raise QuotaExceeded if this user may not make another coach request.

    A per-user override on User.monthly_cost_limit_usd wins over the global
    default, so one heavy user can be handled without loosening the ceiling
    for everyone.
    """
    # 0 is a real value meaning "no coach access", distinct from None
    # meaning "use the default".
    if user.monthly_cost_limit_usd == 0:
        raise QuotaExceeded("💬 הגישה לשיחה עם המאמן כבויה עבורך כרגע.")

    if cost_this_month(session, user.id) >= monthly_limit(user):
        raise QuotaExceeded(
            "💬 הגעת למכסת השימוש החודשית בשיחה עם המאמן. היא מתחדשת בתחילת החודש.\n"
            "גם הסיכומים וההודעות האוטומטיות מושהים עד אז. "
            "כפתורי המדדים המהירים ממשיכים לעבוד כרגיל."
        )


def usage_in_tokens(session: Session, user: User) -> dict:
    """
    The member's own quota, as they see it: this month's use and what is left.

    In tokens at settings.tokens_per_usd, both figures from the same cost the
    limit is checked against - so "nothing left" is exactly when it stops.
    """
    limit, spent = monthly_limit(user), cost_this_month(session, user.id)
    month = _month_start(datetime.now(timezone.utc))
    renews = (month + timedelta(days=32)).replace(day=1)
    return {
        "blocked": limit == 0,
        "limit": round(limit * settings.tokens_per_usd),
        "used": round(spent * settings.tokens_per_usd),
        "left": max(0, round((limit - spent) * settings.tokens_per_usd)),
        "renews": renews.date().isoformat(),
    }


def usage_line(session: Session, user: User) -> str:
    """The same, as one line for the bot's settings screen."""
    use = usage_in_tokens(session, user)
    if use["blocked"]:
        return "🎟 השיחה עם המאמן כבויה עבורך כרגע."
    day = datetime.fromisoformat(use["renews"])
    return (
        f"🎟 *המכסה החודשית:* השתמשת בכ־{use['used']:,} טוקנים מתוך {use['limit']:,}. "
        f"נשארו {use['left']:,}, והמכסה מתחדשת ב־{day.day}.{day.month}."
    )


def usage_report(session: Session) -> list[dict]:
    """
    Per-user totals for this month, heaviest first - the data behind /admin.

    A left join, so a user who has never chatted still appears with zeros.
    Someone registered and silent is exactly who an owner wants to see.
    """
    since = _month_start(datetime.now(timezone.utc))
    rows = session.exec(
        select(
            User.id,
            User.telegram_chat_id,
            User.monthly_cost_limit_usd,
            func.count(UsageEvent.id),
            func.coalesce(func.sum(UsageEvent.cost_usd), 0.0),
            func.coalesce(func.sum(UsageEvent.input_tokens + UsageEvent.output_tokens), 0),
        )
        .join(
            UsageEvent,
            (UsageEvent.user_id == User.id) & (UsageEvent.created_at >= since),
            isouter=True,
        )
        .group_by(User.id, User.telegram_chat_id, User.monthly_cost_limit_usd)
        .order_by(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0).desc())
    ).all()

    return [
        {
            "user_id": r[0],
            "telegram_chat_id": r[1],
            "cost_limit": r[2] if r[2] is not None else settings.member_monthly_limit_usd,
            "api_calls": r[3],
            "cost_usd": float(r[4] or 0.0),
            "tokens": int(r[5] or 0),
        }
        for r in rows
    ]
