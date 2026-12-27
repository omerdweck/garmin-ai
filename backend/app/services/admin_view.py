"""
Owner-facing reports and actions, rendered for Telegram.

Separate from metrics_view because the audience is different: that module
formats one user's data for that user, this one formats everyone's usage for
whoever runs the bot. Keeping them apart is also what makes it obvious at a
glance that no ordinary user path imports anything from here.

Text is Hebrew, like every other user-facing string; comments stay English.
"""

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session, func, select

from app.core import clock
from app.core.config import settings
from app.models.audit_event import RETENTION_DAYS
from app.models.garmin_account import GarminAccount
from app.models.usage_event import UsageEvent
from app.models.user import User
from app.services import audit
from app.services.signup_control import pending_requests, signup_status
from app.services.usage_limits import MAX_LIMIT_USD, usage_report

RLM = "‏"


def _rtl(text: str) -> str:
    return f"{RLM}{text}"


def format_admin_summary(session: Session) -> str:
    """Headline numbers: how many people, what they cost, who stands out."""
    rows = usage_report(session)
    # The calendar month, for everyone together; the rows are each user's own quota month.
    month_start = clock.now_local().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total_cost = session.exec(
        select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
            UsageEvent.created_at >= month_start.astimezone(timezone.utc)
        )
    ).one()

    linked = session.exec(
        select(func.count())
        .select_from(GarminAccount)
        .where(GarminAccount.disconnected_at.is_(None))
    ).one()

    signup = signup_status(session)

    month = datetime.now(timezone.utc).strftime("%m/%Y")
    lines = [
        _rtl(f"📊 *ניהול - {month}*"),
        "",
        _rtl(f"משתמשים: *{signup['users']}/{signup['max_users']}*"),
        _rtl(f"מחוברים לגרמין: *{linked}*"),
        _rtl(f"עלות החודש: *${total_cost:.2f}*"),
        _rtl(f"מודל: {settings.claude_model} · הודעות קצרות: {settings.claude_model_light}"),
        "",
    ]

    # Without an approver nobody can ever be let in, which is a state worth
    # shouting about rather than discovering when a friend says the bot
    # ignored them.
    if not signup["approver_configured"]:
        lines.append(_rtl("⚠️ *אין מאשר מוגדר* - אף אחד לא יכול להצטרף. הגדר ADMIN_CHAT_ID"))
    else:
        lines.append(_rtl("🔒 הרשמה: באישור שלך"))

    if signup["pending"]:
        lines.append(_rtl(f"🙋 *ממתינות לאישור: {signup['pending']}* - `/admin requests`"))
    if signup["full"]:
        lines.append(_rtl("🚧 מלא - הרשמות חדשות נחסמות"))

    lines += [
        "",
        _rtl(f"מכסת ברירת מחדל: ${settings.member_monthly_limit_usd:.2f} לחודש למשתמש"),
    ]

    # Only worth naming people when someone is actually approaching a limit -
    # a list of everyone is what /admin users is for.
    heavy = [r for r in rows if r["cost_limit"] and r["cost_usd"] >= r["cost_limit"] * 0.7]
    if heavy:
        lines += ["", _rtl("⚠️ *מתקרבים למכסה:*")]
        for r in heavy:
            lines.append(_rtl(f"  משתמש {r['user_id']}: ${r['cost_usd']:.2f}"))

    lines += ["", _rtl("`/admin users` לרשימה מלאה")]
    return "\n".join(lines)


def format_admin_users(session: Session) -> str:
    """Every registered user with the usage of their quota month, heaviest first."""
    rows = usage_report(session)
    if not rows:
        return _rtl("אין משתמשים רשומים.")

    lines = [_rtl("👥 *משתמשים* (בחודש המכסה של כל אחד)"), ""]
    for r in rows:
        limit = r["cost_limit"]
        limit_note = " · 🚫 חסום" if limit == 0 else ("" if limit == settings.member_monthly_limit_usd else f" · מכסה ${limit:.2f}")
        lines.append(
            _rtl(f"*#{r['user_id']}* · chat `{r['telegram_chat_id']}`{limit_note}")
        )
        lines.append(
            _rtl(f"   ${r['cost_usd']:.3f} · {r['api_calls']} קריאות · {r['tokens']:,} טוקנים")
        )
    lines += [
        "",
        _rtl("`/admin limit <id> <$>` - מכסה חודשית בדולרים (0 = חסימה)"),
        _rtl("`/admin delete <id>` - מחיקה מלאה"),
    ]
    return "\n".join(lines)


def format_pending_requests(session: Session) -> str:
    """
    Anyone still waiting. Exists because the approval buttons arrive as a
    Telegram notification, and notifications get swiped away - without this
    a missed one means someone waits forever with no way to ask again.
    """
    from app.services.web_auth import pending_signups

    requests = pending_requests(session)
    web_requests = pending_signups(session)
    if not requests and not web_requests:
        return _rtl("אין בקשות ממתינות ✓")

    lines = [_rtl("🙋 *בקשות ממתינות*"), ""]
    for r in requests:
        handle = f"@{r.telegram_username}" if r.telegram_username else "אין שם משתמש"
        lines.append(_rtl(f"`{_code_safe(r.display_name or 'לא צוין')}` · `{_code_safe(handle)}`"))
        lines.append(_rtl(f"   מזהה: `{r.telegram_chat_id}` · {clock.utc_to_local(r.requested_at).strftime('%d/%m %H:%M')}"))
    if requests:
        lines += ["", _rtl("`/admin approve <chat_id>` · `/admin reject <chat_id>`")]

    if web_requests:
        lines += ["", _rtl("🌐 *מהאתר*")]
        for s in web_requests:
            # Inside a code span: the name and address are the requester's own
            # text, and Markdown characters in them must not change the message.
            lines.append(_rtl(f"`{_code_safe(s.display_name)}` · `{_code_safe(s.email)}`"))
            lines.append(_rtl(f"   מזהה בקשה: `{s.id}` · {clock.utc_to_local(s.requested_at).strftime('%d/%m %H:%M')}"))
        lines += ["", _rtl("`/admin webapprove <id>` · `/admin webreject <id>`")]

    lines += ["", _rtl("⚠️ השם והיוזר נבחרים על ידי המבקש - אשר רק אם אתה מזהה.")]
    return "\n".join(lines)


def _code_safe(text: str) -> str:
    """A backtick would end the code span early; nothing else is special inside one."""
    return text.replace("`", "'")


def set_user_limit(session: Session, user_id: int, limit: float) -> str:
    """The user's monthly ceiling in USD; 0 blocks the coach."""
    if not 0 <= limit <= MAX_LIMIT_USD:
        return _rtl(f"❌ מכסה חודשית בין 0 ל־{MAX_LIMIT_USD:g} דולר.")
    user = session.get(User, user_id)
    if user is None:
        return _rtl(f"❌ אין משתמש {user_id}")

    user.monthly_cost_limit_usd = limit
    session.add(user)
    session.commit()

    if limit == 0:
        return _rtl(f"🚫 משתמש {user_id} נחסם משיחה עם המאמן (הנתונים נשמרו).")
    return _rtl(f"✅ מכסת משתמש {user_id} עודכנה ל־${limit:.2f} לחודש.")


def new_member_notice(session: Session, user: User) -> str:
    """The phone notification for the owner when someone joins: plain text, a name not an id."""
    total = session.exec(select(func.count()).select_from(User)).one()
    who = user.display_name or (f"@{user.telegram_username}" if user.telegram_username else f"משתמש {user.id}")
    return f"🆕 משתמש חדש הצטרף: {who}. סה״כ {total} משתמשים."


def format_audit(session: Session, user_id: Optional[int] = None, limit: int = 25) -> str:
    """The latest security events (services/audit.py), newest first."""
    events = audit.recent(session, limit=limit, user_id=user_id)
    title = f"🛡 *יומן אבטחה* · משתמש #{user_id}" if user_id is not None else "🛡 *יומן אבטחה*"
    if not events:
        return _rtl(f"{title}\n\nאין אירועים.")

    lines = [_rtl(title), ""]
    for e in events:
        when = e.at.replace(tzinfo=timezone.utc).astimezone(clock.LOCAL_TZ).strftime("%d/%m %H:%M")
        who = f" · #{e.user_id}" if e.user_id is not None else ""
        where = f" · `{e.ip}`" if e.ip else ""
        lines.append(_rtl(f"{when} {audit.LABELS.get(e.event, e.event)}{who}{where}"))
    lines += ["", _rtl(f"נשמר {RETENTION_DAYS} יום. `/admin audit <id>` - משתמש אחד")]
    return "\n".join(lines)
