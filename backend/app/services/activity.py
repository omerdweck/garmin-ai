"""
Counting how much each member uses the service, cheaply.

Every bot update and every page request adds one to a Redis hash for the
current hour (one HINCRBY, no database write on the request path). A beat
task copies those hashes into activity_hour every 15 minutes.

The copy overwrites rather than adds: each hour's hash holds that hour's
full count until it expires two days later, so running the copy twice, or
a request arriving after a copy, never counts anything twice.

The bot only knows a chat id, and looking up the member on every update
would cost a query per message; the chat id is stored as is and turned
into a member when the hour is copied.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text
from sqlmodel import Session, select

from app.models.activity_hour import CHANNELS
from app.models.user import User

logger = logging.getLogger(__name__)

PREFIX = "activity:"
# chat id -> the Telegram name and @username last seen, for user.display_name.
NAMES_KEY = "activity-names"
# Long enough that a stopped beat can catch up a whole day later.
KEEP_SECONDS = 2 * 24 * 3600


def _hour_key(now: datetime) -> str:
    return PREFIX + now.astimezone(timezone.utc).strftime("%Y%m%d%H")


def _redis():
    from app.services.sync_lock import _redis as client

    return client()


def _add(field: str, now: Optional[datetime] = None, redis=None) -> None:
    """Never lets counting break the request it counts."""
    try:
        r = redis or _redis()
        key = _hour_key(now or datetime.now(timezone.utc))
        pipe = r.pipeline()
        pipe.hincrby(key, field, 1)
        pipe.expire(key, KEEP_SECONDS)
        pipe.execute()
    except Exception:
        logger.debug("Could not count activity", exc_info=True)


def record_user(user_id: int, channel: str, now: Optional[datetime] = None, redis=None) -> None:
    """A page request from a known member ("miniapp" or "web")."""
    if channel in CHANNELS:
        _add(f"u:{user_id}:{channel}", now, redis)


def record_chat(
    chat_id: int,
    now: Optional[datetime] = None,
    redis=None,
    name: Optional[str] = None,
    username: Optional[str] = None,
) -> None:
    """
    A Telegram update from a private chat; the member is found when the hour
    is copied. The name Telegram shows is kept too (one HSET, overwritten),
    so the dashboard can name members who never typed one on the website.
    """
    _add(f"c:{chat_id}", now, redis)
    if name or username:
        try:
            (redis or _redis()).hset(NAMES_KEY, str(chat_id), json.dumps([name or None, username or None]))
        except Exception:
            logger.debug("Could not keep the Telegram name", exc_info=True)


def _update_names(session: Session, r) -> None:
    """Telegram names into user rows. The website name wins: it is the one the member typed for us."""
    seen = r.hgetall(NAMES_KEY)
    if not seen:
        return
    names: dict[int, tuple[Optional[str], Optional[str]]] = {}
    for raw_chat, raw in seen.items():
        try:
            name, username = json.loads(raw)
            names[int(raw_chat)] = ((name or "")[:80] or None, (username or "")[:64] or None)
        except (ValueError, TypeError):
            continue
    if names:
        for user in session.exec(select(User).where(User.telegram_chat_id.in_(list(names)))).all():
            name, username = names[user.telegram_chat_id]
            changed = False
            if username and user.telegram_username != username:
                user.telegram_username = username
                changed = True
            if name and user.display_name != name and not (user.email and user.display_name):
                user.display_name = name
                changed = True
            if changed:
                session.add(user)
        session.commit()
    r.hdel(NAMES_KEY, *seen.keys())


def flush(session: Session, redis=None) -> int:
    """
    Copies every hour still in Redis into activity_hour. Returns the number
    of rows written. Safe to run as often as wanted.
    """
    r = redis or _redis()
    _update_names(session, r)
    rows: dict[tuple[int, datetime, str], int] = {}
    chats: dict[int, list[tuple[datetime, int]]] = {}

    for raw_key in r.scan_iter(PREFIX + "*"):
        key = raw_key.decode() if isinstance(raw_key, bytes) else raw_key
        try:
            hour = datetime.strptime(key[len(PREFIX):], "%Y%m%d%H")
        except ValueError:
            continue
        for raw_field, raw_count in r.hgetall(key).items():
            field = raw_field.decode() if isinstance(raw_field, bytes) else raw_field
            count = int(raw_count)
            parts = field.split(":")
            try:
                if parts[0] == "u" and len(parts) == 3 and parts[2] in CHANNELS:
                    rows[(int(parts[1]), hour, parts[2])] = rows.get((int(parts[1]), hour, parts[2]), 0) + count
                elif parts[0] == "c" and len(parts) == 2:
                    chats.setdefault(int(parts[1]), []).append((hour, count))
            except ValueError:
                continue

    if chats:
        members = session.exec(select(User.telegram_chat_id, User.id).where(User.telegram_chat_id.in_(list(chats)))).all()
        for chat_id, user_id in members:
            for hour, count in chats[chat_id]:
                rows[(user_id, hour, "bot")] = rows.get((user_id, hour, "bot"), 0) + count

    # Only members that still exist: a deleted account's counters may outlive it in Redis.
    if rows:
        alive = set(session.exec(select(User.id).where(User.id.in_({k[0] for k in rows}))).all())
        rows = {k: v for k, v in rows.items() if k[0] in alive}

    for (user_id, hour, channel), count in rows.items():
        session.exec(
            text(
                """
                INSERT INTO activity_hour (user_id, hour, channel, requests)
                VALUES (:user_id, :hour, :channel, :requests)
                ON CONFLICT (user_id, hour, channel) DO UPDATE SET requests = EXCLUDED.requests
                """
            ).bindparams(user_id=user_id, hour=hour, channel=channel, requests=count)
        )
    session.commit()
    return len(rows)


def prune(session: Session, keep_days: int = 400, now: Optional[datetime] = None) -> int:
    """Rows older than about a year: enough for the year view of the dashboard."""
    cutoff = (now or datetime.now(timezone.utc)).replace(tzinfo=None) - timedelta(days=keep_days)
    result = session.exec(text("DELETE FROM activity_hour WHERE hour < :cutoff").bindparams(cutoff=cutoff))
    session.commit()
    return result.rowcount or 0
