"""
The health tab's "day" view: heart rate, stress, Body Battery and steps
through one day - the last 24 hours, or a whole earlier day.

Minute-by-minute data is read live from Garmin and never stored in the
database (see DailyMetric's docstring). Each calendar day is kept in Redis
for a while instead: CACHE_TODAY_SECONDS for today, which is still filling
up, and CACHE_PAST_SECONDS for a finished day. So opening the tab again, or
from the bot and the website, costs Garmin nothing; a day not in the cache
is fetched by the worker (app.tasks.health_day_task), since only it may talk
to Garmin.

All times are epoch milliseconds; the browser shows them in its own time.
"""

import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlmodel import Session, select

from app.core import clock
from app.core.crypto import decrypt
from app.core.garmin_client import (
    GarminAuthError,
    GarminRateLimitError,
    GarminRequestError,
    get_day_heart_rate,
    get_day_steps,
    get_day_stress,
    resume_garmin_session,
)
from app.models.garmin_account import GarminAccount
from app.services import garmin_throttle
from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

MAX_OFFSET = 6  # a week of days back; older days are in the week view
CACHE_TODAY_SECONDS = 10 * 60
CACHE_PAST_SECONDS = 6 * 60 * 60
BUCKET_MS = 5 * 60 * 1000  # charts get one point per 5 minutes
HOUR_MS = 60 * 60 * 1000


class HealthDayError(ValueError):
    """Nothing to show, in words for the member."""


# --- which day ----------------------------------------------------------------


def window(offset: int, now: datetime) -> tuple[int, int, list[date]]:
    """(start ms, end ms, the calendar days it touches). 0 = the last 24 hours."""
    local = now.astimezone(clock.LOCAL_TZ)
    if offset == 0:
        end = local
        start = local - timedelta(hours=24)
        return _ms(start), _ms(end), [start.date(), end.date()]
    day = local.date() - timedelta(days=offset)
    start = datetime(day.year, day.month, day.day, tzinfo=clock.LOCAL_TZ)
    return _ms(start), _ms(start + timedelta(days=1)), [day]


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


# --- reading Garmin's answers -------------------------------------------------


def _column(payload: dict, descriptors_key: str, name: str, default: int) -> int:
    """Where `name` sits in each row; Garmin lists it, and the listed place wins."""
    for item in payload.get(descriptors_key) or []:
        if item.get("key") == name and isinstance(item.get("index"), int):
            return item["index"]
    return default


def _rows(payload: dict, values_key: str, descriptors_key: str, name: str, default: int) -> list[tuple[int, float]]:
    at = _column(payload, descriptors_key, "timestamp", 0)
    col = _column(payload, descriptors_key, name, default)
    out = []
    for row in payload.get(values_key) or []:
        try:
            stamp, value = row[at], row[col]
        except (IndexError, TypeError):
            continue
        if isinstance(stamp, (int, float)) and isinstance(value, (int, float)):
            out.append((int(stamp), float(value)))
    return out


def _gmt(text: str) -> Optional[int]:
    try:
        moment = datetime.fromisoformat(text.split(".")[0])
    except (AttributeError, ValueError):
        return None
    return _ms(moment.replace(tzinfo=timezone.utc))


def parse_day(heart: dict, stress: dict, steps: list) -> dict:
    """Garmin's three answers for one day, as [[ms, value], ...] per metric."""
    heart, stress = heart or {}, stress or {}
    hr = _rows(heart, "heartRateValues", "heartRateValueDescriptors", "heartrate", 1)
    # Negative stress means "couldn't measure" (moving, off the wrist).
    st = [(t, v) for t, v in _rows(stress, "stressValuesArray", "stressValueDescriptorsDTOList", "stressLevel", 1) if v >= 0]
    bb = [
        (t, v)
        for t, v in _rows(stress, "bodyBatteryValuesArray", "bodyBatteryValueDescriptorsDTOList", "bodyBatteryLevel", 2)
        if 0 <= v <= 100
    ]
    walked = []
    for bucket in steps or []:
        stamp = _gmt(bucket.get("startGMT")) if isinstance(bucket, dict) else None
        count = bucket.get("steps") if isinstance(bucket, dict) else None
        if stamp is not None and isinstance(count, (int, float)):
            walked.append((stamp, int(count)))
    resting = heart.get("restingHeartRate")
    return {
        "hr": [list(p) for p in hr],
        "stress": [list(p) for p in st],
        "battery": [list(p) for p in bb],
        "steps": [list(p) for p in walked],
        "resting": resting if isinstance(resting, (int, float)) else None,
    }


# --- the cache ----------------------------------------------------------------


def _key(user_id: int, day: date) -> str:
    return f"health-day:{user_id}:{day.isoformat()}"


def _cached(user_id: int, day: date) -> Optional[dict]:
    try:
        raw = _redis().get(_key(user_id, day))
    except Exception:
        logger.warning("Health day cache unavailable", exc_info=True)
        return None
    return json.loads(raw) if raw else None


def _keep(user_id: int, day: date, parsed: dict, today: date) -> None:
    ttl = CACHE_TODAY_SECONDS if day >= today else CACHE_PAST_SECONDS
    try:
        _redis().set(_key(user_id, day), json.dumps(parsed), ex=ttl)
    except Exception:
        logger.warning("Could not cache a health day", exc_info=True)


def forget(user_id: int) -> None:
    """After a sync the member expects today's latest: drop today's copy."""
    try:
        _redis().delete(_key(user_id, clock.today()))
    except Exception:
        pass


# --- building the view --------------------------------------------------------


def _buckets(points: list, start: int, end: int, how: str) -> list[list]:
    """One value per BUCKET_MS inside the window: the mean, or the last value."""
    grouped: dict[int, list[float]] = {}
    for stamp, value in points:
        if start <= stamp < end:
            grouped.setdefault(stamp - stamp % BUCKET_MS, []).append(value)
    out = []
    for slot in sorted(grouped):
        values = grouped[slot]
        value = values[-1] if how == "last" else sum(values) / len(values)
        out.append([slot, round(value)])
    return out


def build(days: list[dict], start: int, end: int, now_ms: int) -> dict:
    merged = {k: sorted(p for d in days for p in d[k]) for k in ("hr", "stress", "battery", "steps")}
    hr = _buckets(merged["hr"], start, end, "mean")
    stress = _buckets(merged["stress"], start, end, "mean")
    battery = _buckets(merged["battery"], start, end, "last")
    # Steps stay in Garmin's 15-minute buckets: they are counts, not readings.
    steps = [[t, int(v)] for t, v in merged["steps"] if start <= t < end and v > 0]

    raw_hr = [v for t, v in merged["hr"] if start <= t < end]
    raw_stress = [v for t, v in merged["stress"] if start <= t < end]
    levels = [v for _, v in battery]
    rises = [b - a for a, b in zip(levels, levels[1:])]
    last_hr = next((p for p in reversed(merged["hr"]) if start <= p[0] < end), None)
    resting = next((d["resting"] for d in reversed(days) if d.get("resting")), None)

    return {
        "start": start,
        "end": end,
        "now": now_ms,
        "hr": {
            "points": hr,
            "latest": round(last_hr[1]) if last_hr else None,
            "latest_at": last_hr[0] if last_hr else None,
            "min": round(min(raw_hr)) if raw_hr else None,
            "max": round(max(raw_hr)) if raw_hr else None,
            "resting": resting,
        },
        "stress": {
            "points": stress,
            "avg": round(sum(raw_stress) / len(raw_stress)) if raw_stress else None,
            "max": round(max(raw_stress)) if raw_stress else None,
        },
        "battery": {
            "points": battery,
            "latest": levels[-1] if levels else None,
            "high": max(levels) if levels else None,
            "low": min(levels) if levels else None,
            "charged": sum(r for r in rises if r > 0),
            "drained": -sum(r for r in rises if r < 0),
        },
        "steps": {"points": steps, "total": sum(v for _, v in steps)},
        "empty": not (hr or stress or battery or steps),
    }


def from_cache(user_id: int, offset: int, now: Optional[datetime] = None) -> Optional[dict]:
    """The view if every day it needs is cached - the website's fast path."""
    now = now or clock.now_utc()
    start, end, days = window(offset, now)
    parsed = [_cached(user_id, d) for d in days]
    if any(p is None for p in parsed):
        return None
    return build(parsed, start, end, _ms(now))


def load(session: Session, user_id: int, offset: int, now: Optional[datetime] = None) -> dict:
    """(worker) The view, fetching from Garmin whichever days aren't cached."""
    now = now or clock.now_utc()
    start, end, days = window(offset, now)
    parsed = {d: _cached(user_id, d) for d in days}
    missing = [d for d, p in parsed.items() if p is None]

    if missing:
        account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
        if account is None or account.disconnected_at is not None:
            raise HealthDayError("כדי לראות את היום צריך חשבון Garmin מחובר.")
        if garmin_throttle.is_throttled():
            raise HealthDayError("Garmin עמוס כרגע. נסה שוב בעוד כמה דקות.")
        try:
            garmin = resume_garmin_session(decrypt(account.encrypted_token))
            for day in missing:
                iso = day.isoformat()
                parsed[day] = parse_day(
                    get_day_heart_rate(garmin, iso), get_day_stress(garmin, iso), get_day_steps(garmin, iso)
                )
                _keep(user_id, day, parsed[day], now.astimezone(clock.LOCAL_TZ).date())
        except GarminRateLimitError:
            garmin_throttle.mark_throttled()
            raise HealthDayError("Garmin עמוס כרגע. נסה שוב בעוד כמה דקות.")
        except GarminAuthError:
            raise HealthDayError("החיבור לחשבון Garmin פג. צריך להתחבר אליו מחדש דרך הבוט או האתר.")
        except GarminRequestError:
            logger.warning("Garmin refused a health day read for user %s", user_id, exc_info=True)
            raise HealthDayError("Garmin לא החזיר את הנתונים. נסה שוב בעוד רגע.")

    return build([parsed[d] for d in days], start, end, _ms(now))
