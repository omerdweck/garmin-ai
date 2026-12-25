"""
The phone's lock screen widget: its key, and the few numbers it shows.

The key opens one small answer and nothing else - it cannot read the chat or
change anything. That matters because it sits in plain text inside a script
on the phone.

The numbers come from the last sync. The scheduled syncs run twice a day,
which is fine for sleep and readiness but would leave the step count hours
old, so a widget that finds old data asks for a sync and shows the result
the next time iOS refreshes it.
"""

import hashlib
import secrets
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, select

from app.core import clock
from app.models.daily_metric import DailyMetric
from app.models.garmin_account import GarminAccount
from app.models.web_auth import naive_now
from app.models.widget_key import WidgetKey
from app.services import app_sync, audit, readiness

# iOS refreshes a widget every few minutes at best; this keeps one member's
# widget to about one sync an hour while they are awake.
STALE_AFTER = timedelta(hours=1)
AWAKE_HOURS = range(6, 23)
# last_used_at is for the settings page; a write per request would be waste.
TOUCH_EVERY = timedelta(hours=1)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# --- the key ---------------------------------------------------------------------


def create_key(session: Session, user_id: int) -> str:
    """A new key, returned this once. Any earlier key stops working."""
    key = secrets.token_urlsafe(32)
    row = session.exec(select(WidgetKey).where(WidgetKey.user_id == user_id).with_for_update()).first()
    if row is None:
        row = WidgetKey(user_id=user_id, key_hash="")
    row.key_hash = _hash(key)
    row.created_at = naive_now()
    row.last_used_at = None
    row.revoked_at = None
    session.add(row)
    session.commit()
    audit.record(session, audit.WIDGET_KEY_CREATED, user_id=user_id)
    return key


def revoke_key(session: Session, user_id: int) -> None:
    row = session.exec(
        select(WidgetKey).where(WidgetKey.user_id == user_id, WidgetKey.revoked_at.is_(None))
    ).first()
    if row is None:
        return
    row.revoked_at = naive_now()
    session.add(row)
    session.commit()
    audit.record(session, audit.WIDGET_KEY_REVOKED, user_id=user_id)


def key_status(session: Session, user_id: int) -> dict:
    row = session.exec(
        select(WidgetKey).where(WidgetKey.user_id == user_id, WidgetKey.revoked_at.is_(None))
    ).first()
    return {
        "active": row is not None,
        # Naive UTC in the database; the page needs to be told it is UTC.
        "last_used_at": f"{row.last_used_at.isoformat()}Z" if row and row.last_used_at else None,
    }


def user_for_key(session: Session, key: str) -> Optional[int]:
    row = session.exec(
        select(WidgetKey).where(WidgetKey.key_hash == _hash(key), WidgetKey.revoked_at.is_(None))
    ).first()
    if row is None:
        return None
    user_id, now = row.user_id, naive_now()
    if row.last_used_at is None or now - row.last_used_at > TOUCH_EVERY:
        row.last_used_at = now
        session.add(row)
        session.commit()
    return user_id


# --- the numbers -------------------------------------------------------------------


def _resting_hr(session: Session, user_id: int) -> Optional[int]:
    """Today's, or yesterday's until this morning's sync."""
    return session.exec(
        select(DailyMetric.resting_heart_rate)
        .where(
            DailyMetric.user_id == user_id,
            DailyMetric.date >= clock.today() - timedelta(days=1),
            DailyMetric.date <= clock.today(),
            DailyMetric.resting_heart_rate.is_not(None),
        )
        .order_by(DailyMetric.date.desc())
    ).first()


def _numbers(session: Session, user_id: int) -> dict:
    today = session.exec(
        select(
            DailyMetric.steps,
            # The level at the last upload. The table's own columns hold only
            # the day's highest and lowest.
            DailyMetric.raw_json["summary"]["bodyBatteryMostRecentValue"].label("battery"),
        ).where(DailyMetric.user_id == user_id, DailyMetric.date == clock.today())
    ).first()
    return {
        "steps": today.steps if today else None,
        "resting_hr": _resting_hr(session, user_id),
        "body_battery": today.battery if today else None,
    }


def _readiness(session: Session, user_id: int) -> Optional[dict]:
    snap = readiness.snapshot(session, user_id, clock.today())
    verdict = snap.get("verdict")
    if verdict is None:
        return None
    return {
        "level": verdict["level"],
        "title": verdict["title"],
        "advice": verdict["advice"],
        "score": snap["garmin"].get("readiness_score"),
        "sleep_minutes": (snap.get("sleep") or {}).get("last_night_minutes"),
    }


def _ask_for_sync_if_old(session: Session, user_id: int, last_sync) -> None:
    if clock.now_local().hour not in AWAKE_HOURS:
        return
    if last_sync is None or clock.now_utc() - last_sync > STALE_AFTER:
        app_sync.request_sync(session, user_id)  # checks the lock, the throttle and a sync already queued


def data(session: Session, user_id: int) -> dict:
    last_sync = app_sync._utc(
        session.exec(select(GarminAccount.last_sync_at).where(GarminAccount.user_id == user_id)).first()
    )
    _ask_for_sync_if_old(session, user_id, last_sync)
    return {
        "synced_at": last_sync.isoformat() if last_sync else None,
        "readiness": _readiness(session, user_id),
        "numbers": _numbers(session, user_id),
    }
