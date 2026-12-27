"""
Per-user ceilings on Claude usage, and the reporting built on the same data.

Checked *before* the API call, never after: a limit enforced afterwards has
already spent the money it exists to protect.

One ceiling: what the user's calls cost in their own month, in USD.
The month runs from the day they joined (quota_month). It used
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
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone

from sqlmodel import Session, func, select

from app.core import clock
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


def _on_join_day(joined: date, year: int, month: int) -> date:
    """The join day in that month; its last day where the month is too short (joined on the 31st)."""
    return date(year, month, min(joined.day, monthrange(year, month)[1]))


def quota_month(user: User) -> tuple[date, date]:
    """
    The user's current quota month: the day it began and the day it renews.

    It runs from the day of the month the user joined, not from the 1st:
    joined on 20 December, renewed on 20 January, 20 February and so on.
    created_at is set once, so disconnecting and coming back doesn't move it.
    Days are Israeli, like every date a member sees.
    """
    joined, today = clock.utc_to_local_date(user.created_at), clock.today()
    this_month = _on_join_day(joined, today.year, today.month)
    if today >= this_month:
        following = today.replace(day=1) + timedelta(days=32)
        return this_month, _on_join_day(joined, following.year, following.month)
    previous = today.replace(day=1) - timedelta(days=1)
    return _on_join_day(joined, previous.year, previous.month), this_month


def _quota_month_start_utc(user: User) -> datetime:
    return datetime.combine(quota_month(user)[0], time.min, tzinfo=clock.LOCAL_TZ).astimezone(timezone.utc)


def cost_this_month(session: Session, user: User) -> float:
    """
    Total USD this quota month, across every kind of call.

    This includes the daily summary: the point of a cost ceiling is protecting
    the credit balance, and money spent on a user's behalf is still money spent.
    """
    total = session.exec(
        select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
            UsageEvent.user_id == user.id,
            UsageEvent.created_at >= _quota_month_start_utc(user),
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
    return cost_this_month(session, user) >= limit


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

    if cost_this_month(session, user) >= monthly_limit(user):
        renews = quota_month(user)[1]
        raise QuotaExceeded(
            f"💬 הגעת למכסת השימוש החודשית בשיחה עם המאמן. היא מתחדשת ב־{renews.day}.{renews.month}.\n"
            "גם הסיכומים וההודעות האוטומטיות מושהים עד אז. "
            "כפתורי המדדים המהירים ממשיכים לעבוד כרגיל."
        )


def usage_in_tokens(session: Session, user: User) -> dict:
    """
    The member's own quota, as they see it: this month's use and what is left.

    In tokens at settings.tokens_per_usd, both figures from the same cost the
    limit is checked against - so "nothing left" is exactly when it stops.
    """
    limit, spent = monthly_limit(user), cost_this_month(session, user)
    return {
        "blocked": limit == 0,
        "limit": round(limit * settings.tokens_per_usd),
        "used": round(spent * settings.tokens_per_usd),
        "left": max(0, round((limit - spent) * settings.tokens_per_usd)),
        "renews": quota_month(user)[1].isoformat(),
    }


def usage_line(session: Session, user: User) -> str:
    """The same, as one line for the bot's settings screen."""
    use = usage_in_tokens(session, user)
    if use["blocked"]:
        return "🎟 השיחה עם המאמן כבויה עבורך כרגע."
    day = date.fromisoformat(use["renews"])
    return (
        f"🎟 *המכסה החודשית:* השתמשת בכ־{use['used']:,} טוקנים מתוך {use['limit']:,}. "
        f"נשארו {use['left']:,}, והמכסה מתחדשת ב־{day.day}.{day.month}."
    )


def usage_report(session: Session) -> list[dict]:
    """
    Per-user totals for each one's own quota month, heaviest first - the data
    behind /admin.

    A user who has never chatted still appears, with zeros. Someone registered
    and silent is exactly who an owner wants to see.
    """
    report = []
    # A query per user: the months start on different days, and there are at
    # most settings.max_users of them.
    for user in session.exec(select(User)).all():
        calls, cost, tokens = session.exec(
            select(
                func.count(UsageEvent.id),
                func.coalesce(func.sum(UsageEvent.cost_usd), 0.0),
                func.coalesce(func.sum(UsageEvent.input_tokens + UsageEvent.output_tokens), 0),
            ).where(UsageEvent.user_id == user.id, UsageEvent.created_at >= _quota_month_start_utc(user))
        ).one()
        report.append({
            "user_id": user.id,
            "telegram_chat_id": user.telegram_chat_id,
            "cost_limit": monthly_limit(user),
            "api_calls": calls,
            "cost_usd": float(cost or 0.0),
            "tokens": int(tokens or 0),
        })
    return sorted(report, key=lambda r: r["cost_usd"], reverse=True)
