"""
The numbers behind the owner's dashboard, as plain JSON.

Run in the worker, as the full database user: these reports read every
member's rows, which the web processes are not allowed to. The web route
serves a report from a one-minute cache or asks the worker for it
(routers/admin.py, tasks.admin_report_task).

What is shown is counts and metadata only: how much, when, from where.
Never what anyone wrote to the coach, and never anyone's health data.

Days are Israel days and hours are Israel hours, like everything else the
members see; the database keeps UTC.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text
from sqlmodel import Session

from app.core import clock
from app.core.config import settings
from app.models.user import User
from app.services.usage_limits import cost_this_month, quota_month

SECTIONS = ("overview", "users", "ai", "activity", "server", "issues", "feedback", "audit")
RANGES = (7, 30, 90)

# A naive UTC column, read as an Israel wall-clock time.
_TZ = "Asia/Jerusalem"


def _local(column: str) -> str:
    return f"(({column} AT TIME ZONE 'UTC') AT TIME ZONE '{_TZ}')"


def _utc_naive(stamp: datetime) -> datetime:
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


def _local_midnight_utc(day: date) -> datetime:
    """Midnight at the start of an Israel day, as a naive UTC time for comparing with the columns."""
    return _utc_naive(datetime(day.year, day.month, day.day, tzinfo=clock.LOCAL_TZ))


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def _rows(session: Session, sql: str, **params) -> list:
    return list(session.exec(text(sql).bindparams(**params)).all())


def _one(session: Session, sql: str, **params):
    return session.exec(text(sql).bindparams(**params)).one()


TOKENS = "(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens)"


def _names(session: Session) -> dict[int, dict]:
    """How each member appears in the tables: the website name if there is one, and the channels."""
    rows = _rows(
        session,
        """
        SELECT u.id, u.email, u.telegram_chat_id, u.is_active, u.is_admin, u.created_at,
               u.monthly_cost_limit_usd, coalesce(u.display_name, s.display_name), u.telegram_username
        FROM "user" u LEFT JOIN web_signup s ON s.user_id = u.id
        """,
    )
    return {
        r[0]: {
            "id": r[0],
            # Never just a number: the name, else the @username, else the email's name part.
            "name": r[7] or (f"@{r[8]}" if r[8] else None) or ((r[1] or "").split("@")[0]) or f"משתמש {r[0]}",
            "username": r[8],
            "email": r[1],
            "telegram": r[2] is not None,
            "web": r[1] is not None,
            "active": bool(r[3]),
            "admin": bool(r[4]),
            "joined": r[5].replace(tzinfo=timezone.utc).isoformat() if r[5] else None,
            # USD a month; 0 is blocked.
            "cost_limit": r[6] if r[6] is not None else settings.member_monthly_limit_usd,
            "custom_limit": r[6] is not None,
        }
        for r in rows
    }


# --- overview ------------------------------------------------------------------

def overview(session: Session, now: datetime) -> dict:
    today = now.astimezone(clock.LOCAL_TZ).date()
    today_start = _local_midnight_utc(today)
    month_start = _local_midnight_utc(today.replace(day=1))
    now_utc = _utc_naive(now)
    first = today - timedelta(days=13)
    since = _local_midnight_utc(first)

    users = _one(
        session,
        """
        SELECT count(*) FILTER (WHERE is_active),
               count(*) FILTER (WHERE is_active AND created_at >= :week),
               count(*) FILTER (WHERE is_active AND telegram_chat_id IS NOT NULL),
               count(*) FILTER (WHERE is_active AND email IS NOT NULL)
        FROM "user"
        """,
        week=now_utc - timedelta(days=7),
    )
    garmin = _one(session, "SELECT count(*) FROM garmin_account WHERE disconnected_at IS NULL")
    active = _one(
        session,
        """
        SELECT count(DISTINCT user_id) FILTER (WHERE hour >= :today),
               count(DISTINCT user_id) FILTER (WHERE hour >= :d7),
               count(DISTINCT user_id) FILTER (WHERE hour >= :d30)
        FROM activity_hour WHERE hour >= :d30
        """,
        today=today_start, d7=now_utc - timedelta(days=7), d30=now_utc - timedelta(days=30),
    )
    messages_today = _one(
        session, "SELECT count(*) FROM chat_message WHERE role = 'user' AND created_at >= :t", t=today_start
    )[0]
    ai = _one(
        session,
        f"""
        SELECT coalesce(sum({TOKENS}) FILTER (WHERE created_at >= :today), 0),
               coalesce(sum(cost_usd) FILTER (WHERE created_at >= :today), 0),
               coalesce(sum({TOKENS}), 0),
               coalesce(sum(cost_usd), 0)
        FROM usage_event WHERE created_at >= :month
        """,
        today=today_start, month=month_start,
    )

    # Fourteen days of the four lines the tiles draw under their numbers.
    per_day: dict[date, dict] = {d: {"active": 0, "messages": 0, "tokens": 0, "cost": 0.0} for d in _days(first, today)}
    for day, n in _rows(
        session,
        f"SELECT {_local('hour')}::date, count(DISTINCT user_id) FROM activity_hour WHERE hour >= :s GROUP BY 1",
        s=since,
    ):
        if day in per_day:
            per_day[day]["active"] = n
    for day, n in _rows(
        session,
        f"SELECT {_local('created_at')}::date, count(*) FROM chat_message WHERE role = 'user' AND created_at >= :s GROUP BY 1",
        s=since,
    ):
        if day in per_day:
            per_day[day]["messages"] = n
    for day, tokens, cost in _rows(
        session,
        f"SELECT {_local('created_at')}::date, sum({TOKENS}), coalesce(sum(cost_usd), 0) FROM usage_event WHERE created_at >= :s GROUP BY 1",
        s=since,
    ):
        if day in per_day:
            per_day[day]["tokens"] = int(tokens or 0)
            per_day[day]["cost"] = round(float(cost or 0), 4)

    names = _names(session)
    newest = sorted((u for u in names.values() if u["active"]), key=lambda u: u["joined"] or "", reverse=True)[:5]

    return {
        "users": {
            "total": users[0], "new_7d": users[1], "telegram": users[2], "web": users[3], "garmin": garmin[0],
        },
        "active": {"today": active[0], "d7": active[1], "d30": active[2]},
        "messages_today": messages_today,
        "tokens": {"today": int(ai[0]), "month": int(ai[2])},
        "cost": {"today": round(float(ai[1]), 4), "month": round(float(ai[3]), 4)},
        "days": [{"date": d.isoformat(), **v} for d, v in per_day.items()],
        "newest": newest,
        "issues": _open_issue_counts(session),
        "feedback": {"new": int(_one(session, "SELECT count(*) FROM feedback WHERE status = 'new'")[0])},
        "requests": _pending_count(session),
    }


def _pending_count(session: Session) -> int:
    row = _one(
        session,
        """
        SELECT (SELECT count(*) FROM join_request WHERE status = 'pending')
             + (SELECT count(*) FROM web_signup WHERE status = 'pending')
        """,
    )
    return int(row[0])


def _iso(stamp) -> Optional[str]:
    """A naive UTC stamp from the database, as the browser reads it."""
    if stamp is None:
        return None
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).isoformat()


def _open_issue_counts(session: Session) -> dict:
    row = _one(
        session,
        """
        SELECT count(*), count(*) FILTER (WHERE severity = 'critical' AND acknowledged_at IS NULL)
        FROM incident WHERE resolved_at IS NULL
        """,
    )
    return {"open": int(row[0]), "critical": int(row[1])}


# --- users ---------------------------------------------------------------------

def users(session: Session, now: datetime, days: int) -> dict:
    since = _utc_naive(now) - timedelta(days=days)
    names = _names(session)
    stats: dict[int, dict] = {
        uid: {
            **info,
            "last_active": None, "requests": 0, "channels_used": [],
            "messages": 0, "tokens": 0, "cost": 0.0, "calls": 0,
            "garmin": None,
        }
        for uid, info in names.items()
    }

    for uid, last in _rows(session, "SELECT user_id, max(hour) FROM activity_hour GROUP BY user_id"):
        if uid in stats and last is not None:
            stats[uid]["last_active"] = last.replace(tzinfo=timezone.utc).isoformat()
    for uid, channel, n in _rows(
        session,
        "SELECT user_id, channel, sum(requests) FROM activity_hour WHERE hour >= :s GROUP BY user_id, channel",
        s=since,
    ):
        if uid in stats:
            stats[uid]["requests"] += int(n)
            stats[uid]["channels_used"].append(channel)
    for uid, n in _rows(
        session,
        "SELECT user_id, count(*) FROM chat_message WHERE role = 'user' AND created_at >= :s GROUP BY user_id",
        s=since,
    ):
        if uid in stats:
            stats[uid]["messages"] = n
    for uid, tokens, cost, calls in _rows(
        session,
        f"SELECT user_id, sum({TOKENS}), coalesce(sum(cost_usd), 0), count(*) FROM usage_event WHERE created_at >= :s GROUP BY user_id",
        s=since,
    ):
        if uid in stats:
            stats[uid].update(tokens=int(tokens or 0), cost=round(float(cost or 0), 4), calls=calls)
    for uid, linked, disconnected, last_sync, error in _rows(
        session, "SELECT user_id, linked_at, disconnected_at, last_sync_at, last_sync_error FROM garmin_account"
    ):
        if uid in stats:
            stats[uid]["garmin"] = {
                "linked": disconnected is None,
                "last_sync": last_sync.replace(tzinfo=timezone.utc).isoformat() if last_sync else None,
                # The first line only: enough to tell "login expired" from "Garmin was down".
                "error": (error or "").splitlines()[0][:160] if error else None,
            }

    for u in stats.values():
        u["blocked"] = u["cost_limit"] == 0
    rows = sorted(stats.values(), key=lambda u: (u["cost"], u["requests"]), reverse=True)
    requests = {
        "telegram": [
            {"chat_id": r[0], "name": r[1] or "בלי שם", "username": r[2], "requested_at": _iso(r[3])}
            for r in _rows(
                session,
                "SELECT telegram_chat_id, display_name, telegram_username, requested_at FROM join_request "
                "WHERE status = 'pending' ORDER BY requested_at",
            )
        ],
        "web": [
            {"id": r[0], "name": r[1], "email": r[2], "requested_at": _iso(r[3])}
            for r in _rows(
                session,
                "SELECT id, display_name, email, coalesce(email_verified_at, requested_at) FROM web_signup "
                "WHERE status = 'pending' ORDER BY requested_at",
            )
        ],
    }
    return {
        "days": days, "users": rows, "requests": requests,
        "default_limit": settings.member_monthly_limit_usd, "max_users": settings.max_users,
    }


# --- AI usage ------------------------------------------------------------------

def ai(session: Session, now: datetime, days: int) -> dict:
    today = now.astimezone(clock.LOCAL_TZ).date()
    first = today - timedelta(days=days - 1)
    since = _local_midnight_utc(first)

    kinds: set[str] = set()
    per_day: dict[date, dict] = {d: {"tokens": defaultdict(int), "cost": 0.0, "calls": 0} for d in _days(first, today)}
    for day, kind, tokens, cost, calls in _rows(
        session,
        f"""
        SELECT {_local('created_at')}::date, kind, sum({TOKENS}), coalesce(sum(cost_usd), 0), count(*)
        FROM usage_event WHERE created_at >= :s GROUP BY 1, 2
        """,
        s=since,
    ):
        if day in per_day:
            kinds.add(kind)
            per_day[day]["tokens"][kind] += int(tokens or 0)
            per_day[day]["cost"] += float(cost or 0)
            per_day[day]["calls"] += calls

    totals = _one(
        session,
        """
        SELECT coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0),
               coalesce(sum(cache_read_tokens), 0), coalesce(sum(cache_write_tokens), 0),
               coalesce(sum(cost_usd), 0), count(*), count(DISTINCT user_id)
        FROM usage_event WHERE created_at >= :s
        """,
        s=since,
    )
    by_model = [
        {"model": m, "tokens": int(t or 0), "cost": round(float(c or 0), 4), "calls": n}
        for m, t, c, n in _rows(
            session,
            f"SELECT model, sum({TOKENS}), coalesce(sum(cost_usd), 0), count(*) FROM usage_event WHERE created_at >= :s GROUP BY model ORDER BY 3 DESC",
            s=since,
        )
    ]
    by_kind = [
        {"kind": k, "tokens": int(t or 0), "cost": round(float(c or 0), 4), "calls": n}
        for k, t, c, n in _rows(
            session,
            f"SELECT kind, sum({TOKENS}), coalesce(sum(cost_usd), 0), count(*) FROM usage_event WHERE created_at >= :s GROUP BY kind ORDER BY 3 DESC",
            s=since,
        )
    ]
    names = _names(session)
    top = [
        {"id": uid, "name": names.get(uid, {}).get("name", ""), "tokens": int(t or 0), "cost": round(float(c or 0), 4), "calls": n}
        for uid, t, c, n in _rows(
            session,
            f"""
            SELECT user_id, sum({TOKENS}), coalesce(sum(cost_usd), 0), count(*)
            FROM usage_event WHERE created_at >= :s GROUP BY user_id ORDER BY 3 DESC LIMIT 10
            """,
            s=since,
        )
    ]

    # This calendar month, day by day and added up.
    month_first = today.replace(day=1)
    month_cost = dict(
        _rows(
            session,
            f"SELECT {_local('created_at')}::date, coalesce(sum(cost_usd), 0) FROM usage_event WHERE created_at >= :s GROUP BY 1",
            s=_local_midnight_utc(month_first),
        )
    )
    running, month = 0.0, []
    for d in _days(month_first, today):
        running += float(month_cost.get(d, 0) or 0)
        month.append({"date": d.isoformat(), "cost": round(running, 4)})

    input_tokens, output_tokens, cache_read, cache_write = (int(v) for v in totals[:4])
    prompt = input_tokens + cache_read + cache_write
    return {
        "days": days,
        "kinds": sorted(kinds),
        "daily": [
            {"date": d.isoformat(), "tokens": dict(v["tokens"]), "cost": round(v["cost"], 4), "calls": v["calls"]}
            for d, v in per_day.items()
        ],
        "totals": {
            "input": input_tokens, "output": output_tokens, "cache_read": cache_read, "cache_write": cache_write,
            "cost": round(float(totals[4]), 4), "calls": totals[5], "users": totals[6],
            # The share of the prompt that was read from the cache at a tenth of the price.
            "cache_hit": round(cache_read / prompt, 3) if prompt else None,
        },
        "by_model": by_model,
        "by_kind": by_kind,
        "top_users": top,
        "month": {"days": month},
    }


# --- activity and load ---------------------------------------------------------

def activity(session: Session, now: datetime, days: int, redis=None) -> dict:
    today = now.astimezone(clock.LOCAL_TZ).date()
    first = today - timedelta(days=days - 1)
    since = _local_midnight_utc(first)

    # Sunday-first, like the calendar in Israel: Postgres' dow is 0 on Sunday.
    heat = [
        [int(dow), int(hour), int(n)]
        for dow, hour, n in _rows(
            session,
            f"""
            SELECT extract(dow FROM {_local('hour')}), extract(hour FROM {_local('hour')}), sum(requests)
            FROM activity_hour WHERE hour >= :s GROUP BY 1, 2
            """,
            s=since,
        )
    ]

    # Who was active on which day, from 30 days before the range so the
    # first days' monthly line is already full.
    look_from = first - timedelta(days=29)
    seen: dict[date, set[int]] = defaultdict(set)
    for day, uid in _rows(
        session,
        f"SELECT DISTINCT {_local('hour')}::date, user_id FROM activity_hour WHERE hour >= :s",
        s=_local_midnight_utc(look_from),
    ):
        seen[day].add(uid)
    channels: dict[date, dict] = defaultdict(lambda: {"bot": 0, "miniapp": 0, "web": 0})
    for day, channel, n in _rows(
        session,
        f"SELECT {_local('hour')}::date, channel, sum(requests) FROM activity_hour WHERE hour >= :s GROUP BY 1, 2",
        s=since,
    ):
        channels[day][channel] = int(n)

    def active_in(last: date, span: int) -> int:
        members: set[int] = set()
        for i in range(span):
            members |= seen.get(last - timedelta(days=i), set())
        return len(members)

    daily = [
        {
            "date": d.isoformat(),
            "dau": active_in(d, 1), "wau": active_in(d, 7), "mau": active_in(d, 30),
            **channels[d],
        }
        for d in _days(first, today)
    ]

    queues: dict[str, Optional[int]] = {}
    throttled = None
    if redis is not None:
        from app.services import garmin_throttle
        from app.services.health import QUEUE_LIMITS

        for queue in QUEUE_LIMITS:
            try:
                queues[queue] = int(redis.llen(queue))
            except Exception:
                queues[queue] = None
        try:
            throttled = bool(garmin_throttle.is_throttled())
        except Exception:
            throttled = None

    stale_cutoff = _utc_naive(now) - timedelta(hours=30)
    sync = _one(
        session,
        """
        SELECT count(*) FILTER (WHERE disconnected_at IS NULL),
               count(*) FILTER (WHERE disconnected_at IS NULL AND (last_sync_at IS NULL OR last_sync_at < :stale)),
               count(*) FILTER (WHERE disconnected_at IS NULL AND last_sync_error IS NOT NULL)
        FROM garmin_account
        """,
        stale=stale_cutoff,
    )
    return {
        "days": days,
        "heatmap": heat,
        "daily": daily,
        "queues": queues,
        "garmin": {"linked": sync[0], "stale": sync[1], "errors": sync[2], "throttled": throttled},
    }


# --- server ----------------------------------------------------------------------

SAMPLE_STALE_MINUTES = 25


def server(session: Session, now: datetime, days: int) -> dict:
    """The host's readings (models/server_sample.py): 10-minute points for a week, hourly averages beyond."""
    since = _utc_naive(now) - timedelta(days=days)
    bucket = "at" if days <= 7 else "date_trunc('hour', at)"
    points = _rows(
        session,
        f"""
        SELECT {bucket} AS t, avg(load1), max(cpu_count), avg(mem_used_pct), avg(disk_used_pct),
               min(services_up), max(services_total), bool_and(site_ok), sum(error_lines), max(backup_age_h)
        FROM server_sample WHERE at >= :since GROUP BY 1 ORDER BY 1
        """,
        since=since,
    )
    newest = _rows(
        session,
        """
        SELECT at, load1, cpu_count, mem_used_pct, disk_used_pct, services_up, services_total,
               site_ok, error_lines, backup_age_h, commit
        FROM server_sample ORDER BY at DESC LIMIT 1
        """,
    )
    latest = newest[0] if newest else None  # none yet right after the first deploy
    now_view = None
    if latest is not None:
        age = (_utc_naive(now) - latest[0]).total_seconds() / 60
        now_view = {
            "at": latest[0].isoformat() + "Z",
            "stale": age > SAMPLE_STALE_MINUTES,
            "load1": round(float(latest[1]), 2),
            "cpu_count": latest[2],
            "mem_used_pct": round(float(latest[3]), 1),
            "disk_used_pct": round(float(latest[4]), 1),
            "services_up": latest[5],
            "services_total": latest[6],
            "site_ok": latest[7],
            "error_lines": latest[8],
            "backup_age_h": latest[9],
            "commit": latest[10],
        }
    return {
        "days": days,
        "now": now_view,
        "points": [
            {
                "t": r[0].isoformat() + "Z",
                "load_pct": round(float(r[1]) * 100 / max(int(r[2] or 1), 1), 1),
                "mem": round(float(r[3]), 1),
                "disk": round(float(r[4]), 1),
                "services_down": int(r[6] or 0) - int(r[5] or 0),
                "site_ok": bool(r[7]),
                "errors": int(r[8] or 0),
                "backup_age_h": r[9],
            }
            for r in points
        ],
    }


# --- issues ----------------------------------------------------------------------

ISSUE_LABELS = {
    "stale_sync": "סנכרון Garmin", "queue": "עומס בתור", "ai_budget": "תקציב AI",
    "disk": "דיסק", "memory": "זיכרון", "backup": "גיבוי", "backup_failed": "גיבוי",
    "down": "שירותים", "site": "האתר", "heartbeat": "בדיקת האפליקציה", "errors": "שגיאות בלוגים",
    "failed_logins": "כניסות כושלות", "admin_denied": "גישה לניהול",
}


def issues(session: Session, now: datetime, days: int) -> dict:
    """Open incidents first, then what closed in the range, newest first."""
    since = _utc_naive(now) - timedelta(days=days)
    rows = _rows(
        session,
        """
        SELECT id, source, key, severity, text, opened_at, last_seen_at, resolved_at, acknowledged_at
        FROM incident
        WHERE resolved_at IS NULL OR resolved_at >= :since
        ORDER BY resolved_at IS NOT NULL, severity = 'warning', opened_at DESC
        LIMIT 300
        """,
        since=since,
    )

    def iso(stamp):
        return stamp.isoformat() + "Z" if stamp else None

    out = []
    for r in rows:
        end = r[7] or _utc_naive(now)
        out.append({
            "id": r[0], "source": r[1], "key": r[2], "severity": r[3], "text": r[4],
            "label": ISSUE_LABELS.get(r[2].split(":")[0], r[2]),
            "opened_at": iso(r[5]), "last_seen_at": iso(r[6]), "resolved_at": iso(r[7]),
            "acknowledged_at": iso(r[8]), "minutes": int((end - r[5]).total_seconds() // 60),
        })
    resolved = [i for i in out if i["resolved_at"]]
    return {
        "days": days,
        "open": [i for i in out if not i["resolved_at"]],
        "resolved": resolved,
        "counts": {
            "resolved": len(resolved),
            "median_minutes": sorted(i["minutes"] for i in resolved)[len(resolved) // 2] if resolved else None,
        },
    }


# --- feedback --------------------------------------------------------------------

FEEDBACK_LABELS = {"bug": "באג", "idea": "רעיון", "other": "אחר"}


def feedback(session: Session, now: datetime, days: int) -> dict:
    """Everything still open, whenever it came; what was closed, within the range."""
    since = _utc_naive(now) - timedelta(days=days)
    names = _names(session)
    rows = _rows(
        session,
        """
        SELECT id, user_id, channel, category, text, context, created_at, status, admin_reply, replied_at
        FROM feedback
        WHERE status <> 'done' OR created_at >= :since
        ORDER BY status = 'done', created_at DESC
        LIMIT 300
        """,
        since=since,
    )
    items = [
        {
            "id": r[0], "user_id": r[1], "name": names.get(r[1], {}).get("name", f"משתמש {r[1]}"),
            "channel": r[2], "category": r[3], "label": FEEDBACK_LABELS.get(r[3], r[3]), "text": r[4],
            "context": r[5], "created_at": _iso(r[6]), "status": r[7], "reply": r[8], "replied_at": _iso(r[9]),
        }
        for r in rows
    ]
    counts = {s: sum(1 for i in items if i["status"] == s) for s in ("new", "read", "done")}
    return {"days": days, "items": items, "counts": counts}


# --- the security log -----------------------------------------------------------------

def audit_log(session: Session, now: datetime, days: int) -> dict:
    """The newest 500 events in the range; the screen filters them by member and kind."""
    from app.services.audit import LABELS

    since = _utc_naive(now) - timedelta(days=days)
    names = _names(session)
    rows = _rows(
        session,
        "SELECT id, at, event, user_id, ip, detail FROM audit_event WHERE at >= :since ORDER BY id DESC LIMIT 500",
        since=since,
    )
    events = []
    for r in rows:
        detail = r[5] or {}
        by = detail.get("by") if isinstance(detail, dict) else None
        events.append({
            "id": r[0], "at": _iso(r[1]), "event": r[2], "label": LABELS.get(r[2], r[2]),
            "user_id": r[3], "name": names[r[3]]["name"] if r[3] in names else (f"משתמש {r[3]}" if r[3] else None),
            "by": names[by]["name"] if by in names else None,
            "ip": r[4], "detail": detail,
        })
    kinds = sorted({e["event"] for e in events})
    return {"days": days, "events": events, "kinds": [{"event": k, "label": LABELS.get(k, k)} for k in kinds]}


# --- one member -----------------------------------------------------------------------

def member(session: Session, now: datetime, days: int, user_id: int) -> dict:
    from app.services.audit import LABELS

    names = _names(session)
    if user_id not in names:
        return {"found": False}
    today = now.astimezone(clock.LOCAL_TZ).date()
    first = today - timedelta(days=days - 1)
    since = _local_midnight_utc(first)
    per_day = {d: {"requests": 0, "messages": 0, "tokens": 0, "cost": 0.0} for d in _days(first, today)}
    for day, n in _rows(
        session,
        f"SELECT {_local('hour')}::date, sum(requests) FROM activity_hour WHERE user_id = :u AND hour >= :s GROUP BY 1",
        u=user_id, s=since,
    ):
        if day in per_day:
            per_day[day]["requests"] = int(n)
    for day, n in _rows(
        session,
        f"SELECT {_local('created_at')}::date, count(*) FROM chat_message "
        "WHERE user_id = :u AND role = 'user' AND created_at >= :s GROUP BY 1",
        u=user_id, s=since,
    ):
        if day in per_day:
            per_day[day]["messages"] = n
    for day, tokens, cost in _rows(
        session,
        f"SELECT {_local('created_at')}::date, sum({TOKENS}), coalesce(sum(cost_usd), 0) FROM usage_event "
        "WHERE user_id = :u AND created_at >= :s GROUP BY 1",
        u=user_id, s=since,
    ):
        if day in per_day:
            per_day[day]["tokens"] = int(tokens or 0)
            per_day[day]["cost"] = round(float(cost or 0), 4)
    by_kind = [
        {"kind": k, "tokens": int(tok or 0), "cost": round(float(c or 0), 4), "calls": n}
        for k, tok, c, n in _rows(
            session,
            f"SELECT kind, sum({TOKENS}), coalesce(sum(cost_usd), 0), count(*) FROM usage_event "
            "WHERE user_id = :u AND created_at >= :s GROUP BY kind ORDER BY 2 DESC",
            u=user_id, s=since,
        )
    ]
    garmin = _rows(
        session,
        "SELECT linked_at, disconnected_at, last_sync_at, last_sync_error FROM garmin_account WHERE user_id = :u",
        u=user_id,
    )
    events = [
        {"at": _iso(r[0]), "event": r[1], "label": LABELS.get(r[1], r[1]), "ip": r[2]}
        for r in _rows(
            session,
            "SELECT at, event, ip FROM audit_event WHERE user_id = :u ORDER BY id DESC LIMIT 30",
            u=user_id,
        )
    ]
    row = session.get(User, user_id)
    sent = _one(session, "SELECT count(*) FROM feedback WHERE user_id = :u", u=user_id)[0]
    return {
        "found": True,
        "days": days,
        "user": {**names[user_id], "blocked": names[user_id]["cost_limit"] == 0},
        "default_limit": settings.member_monthly_limit_usd,
        # What the limit is checked against, whatever range the page shows.
        "month_cost": round(cost_this_month(session, row), 4),
        "renews": quota_month(row)[1].isoformat(),
        "per_day": [{"date": d.isoformat(), **v} for d, v in per_day.items()],
        "by_kind": by_kind,
        "garmin": {
            "linked": garmin[0][1] is None, "linked_at": _iso(garmin[0][0]), "last_sync": _iso(garmin[0][2]),
            "error": (garmin[0][3] or "").splitlines()[0][:200] if garmin[0][3] else None,
        } if garmin else None,
        "events": events,
        "feedback_sent": int(sent),
    }


def build(session: Session, section: str, days: int, now: Optional[datetime] = None, redis=None) -> dict:
    now = now or datetime.now(timezone.utc)
    if section == "overview":
        return overview(session, now)
    if section == "users":
        return users(session, now, days)
    if section == "ai":
        return ai(session, now, days)
    if section == "activity":
        return activity(session, now, days, redis)
    if section == "server":
        return server(session, now, days)
    if section == "issues":
        return issues(session, now, days)
    if section == "feedback":
        return feedback(session, now, days)
    if section == "audit":
        return audit_log(session, now, days)
    if section.startswith("member-") and section[7:].isdigit():
        return member(session, now, days, int(section[7:]))
    raise ValueError(f"unknown section {section!r}")


# --- the one-minute cache the web route reads ----------------------------------

CACHE_SECONDS = 60


def cache_key(section: str, days: int) -> str:
    return f"admin-report:{section}:{days}"


def cached(section: str, days: int) -> Optional[dict]:
    import json

    from app.services.sync_lock import _redis

    try:
        raw = _redis().get(cache_key(section, days))
    except Exception:
        return None
    return json.loads(raw) if raw else None


def keep(section: str, days: int, report: dict) -> None:
    import json

    from app.services.sync_lock import _redis

    try:
        _redis().set(cache_key(section, days), json.dumps(report, default=str), ex=CACHE_SECONDS)
    except Exception:
        pass


def forget(*sections: str) -> None:
    """Drop cached screens after a change, so the next look is fresh. Issues also show on the overview."""
    from app.services.sync_lock import _redis

    names = set(sections) | ({"overview"} if {"issues", "feedback"} & set(sections) else set())
    try:
        _redis().delete(*[cache_key(s, d) for s in names for d in RANGES])
    except Exception:
        pass
