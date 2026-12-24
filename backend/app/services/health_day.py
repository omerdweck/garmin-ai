"""
The health tab's "day" view: one calendar day (today so far, or an earlier
day) - the day's totals (steps, calories, heart rate, stress, Body Battery,
intensity minutes), the night that ended that morning, and heart rate,
stress, Body Battery and steps through the day.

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
from app.core.config import settings
from app.core.garmin_client import (
    GarminAuthError,
    GarminRateLimitError,
    GarminRequestError,
    get_day_heart_rate,
    get_day_sleep,
    get_day_steps,
    get_day_stress,
    get_day_totals,
    measured_stress,
)
from app.services.garmin_session import open_garmin
from app.models.garmin_account import GarminAccount
from app.services import garmin_throttle
from app.services.sleep_details import extract_sleep_details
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


def window(offset: int, now: datetime) -> tuple[int, int, date]:
    """(start ms, end ms, the day): midnight to midnight in Israel. 0 = today."""
    day = now.astimezone(clock.LOCAL_TZ).date() - timedelta(days=offset)
    start = datetime(day.year, day.month, day.day, tzinfo=clock.LOCAL_TZ)
    return _ms(start), _ms(start + timedelta(days=1)), day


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


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _minutes(seconds):
    seconds = _num(seconds)
    return round(seconds / 60) if seconds is not None else None


def _summary(summary: dict) -> dict:
    """The day's totals, from the same daily summary the sync stores."""
    s = summary or {}
    moderate, vigorous = _num(s.get("moderateIntensityMinutes")), _num(s.get("vigorousIntensityMinutes"))
    return {
        "steps": _num(s.get("totalSteps")),
        "step_goal": _num(s.get("dailyStepGoal")),
        "distance_m": _num(s.get("totalDistanceMeters")),
        "calories": _num(s.get("totalKilocalories")),
        "active_calories": _num(s.get("activeKilocalories")),
        "floors": _num(s.get("floorsAscended")),
        # Garmin's own count: vigorous minutes count double.
        "intensity_minutes": (moderate or 0) + 2 * (vigorous or 0) if moderate is not None or vigorous is not None else None,
        "resting_hr": _num(s.get("restingHeartRate")),
        "min_hr": _num(s.get("minHeartRate")),
        "max_hr": _num(s.get("maxHeartRate")),
        "avg_stress": measured_stress(s.get("averageStressLevel")),
        "battery_high": _num(s.get("bodyBatteryHighestValue")),
        "battery_low": _num(s.get("bodyBatteryLowestValue")),
    }


# Garmin's codes for the stages in sleepLevels.
SLEEP_STAGE = {0: "deep", 1: "light", 2: "rem", 3: "awake"}


def _timeline(sleep: dict) -> list[list]:
    """
    [[start ms, end ms, stage], ...] in order, or [] when Garmin sent none
    (older watches): the page then draws the plain stage totals.
    """
    out = []
    for level in (sleep or {}).get("sleepLevels") or []:
        if not isinstance(level, dict):
            continue
        start, end = _gmt(level.get("startGMT")), _gmt(level.get("endGMT"))
        code = _num(level.get("activityLevel"))
        stage = SLEEP_STAGE.get(code) if code is not None else None
        if start is None or end is None or end <= start or stage is None:
            continue
        out.append([start, end, stage])
    return sorted(out)


def _sleep(sleep: dict) -> Optional[dict]:
    """The night that ended on this day's morning, or None if none was recorded."""
    dto = (sleep or {}).get("dailySleepDTO") or {}
    total = _minutes(dto.get("sleepTimeSeconds"))
    if not total:
        return None
    details = extract_sleep_details(sleep)
    hhmm = lambda moment: moment.strftime("%H:%M") if moment else None  # noqa: E731
    return {
        "minutes": total,
        "deep": _minutes(dto.get("deepSleepSeconds")) or 0,
        "light": _minutes(dto.get("lightSleepSeconds")) or 0,
        "rem": _minutes(dto.get("remSleepSeconds")) or 0,
        "awake": _minutes(dto.get("awakeSleepSeconds")) or 0,
        "score": details["sleep_score"],
        "qualifier": details["sleep_score_qualifier"],
        "bed": hhmm(details["sleep_start_local"]),
        "wake": hhmm(details["sleep_end_local"]),
        "hrv": _num((sleep or {}).get("avgOvernightHrv")),
        "respiration": _num(dto.get("averageRespirationValue")),
        "timeline": _timeline(sleep),
    }


def parse_day(heart: dict, stress: dict, steps: list, summary: Optional[dict] = None, sleep: Optional[dict] = None) -> dict:
    """Garmin's answers for one day: the totals, the night, and [[ms, value], ...] per metric."""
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
        "summary": _summary(summary),
        "sleep": _sleep(sleep),
    }


# --- the cache ----------------------------------------------------------------


def _key(user_id: int, day: date) -> str:
    return f"health-day:v3:{user_id}:{day.isoformat()}"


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


def build(parsed: dict, start: int, end: int, now_ms: int) -> dict:
    hr = _buckets(parsed["hr"], start, end, "mean")
    stress = _buckets(parsed["stress"], start, end, "mean")
    battery = _buckets(parsed["battery"], start, end, "last")
    # Steps stay in Garmin's 15-minute buckets: they are counts, not readings.
    steps = [[t, int(v)] for t, v in parsed["steps"] if start <= t < end and v > 0]

    raw_hr = [v for t, v in parsed["hr"] if start <= t < end]
    raw_stress = [v for t, v in parsed["stress"] if start <= t < end]
    levels = [v for _, v in battery]
    rises = [b - a for a, b in zip(levels, levels[1:])]
    last_at = max((p[0] for k in ("hr", "stress", "battery") for p in parsed[k] if start <= p[0] < end), default=None)
    totals = parsed.get("summary") or {}

    def first(*values):
        return next((v for v in values if v is not None), None)

    return {
        "start": start,
        "end": end,
        "now": now_ms,
        # When the watch last handed Garmin a reading: later readings are
        # still on the watch until its next sync with Garmin Connect.
        "last_reading_at": last_at,
        "summary": {
            "steps": first(totals.get("steps"), sum(v for _, v in steps) if steps else None),
            "step_goal": totals.get("step_goal"),
            "distance_m": totals.get("distance_m"),
            "calories": totals.get("calories"),
            "active_calories": totals.get("active_calories"),
            "floors": totals.get("floors"),
            "intensity_minutes": totals.get("intensity_minutes"),
            "avg_hr": round(sum(raw_hr) / len(raw_hr)) if raw_hr else None,
            "resting_hr": first(totals.get("resting_hr"), parsed.get("resting")),
            "min_hr": first(totals.get("min_hr"), round(min(raw_hr)) if raw_hr else None),
            "max_hr": first(totals.get("max_hr"), round(max(raw_hr)) if raw_hr else None),
            "avg_stress": first(totals.get("avg_stress"), round(sum(raw_stress) / len(raw_stress)) if raw_stress else None),
            "battery_now": levels[-1] if levels else None,
            "battery_high": first(totals.get("battery_high"), max(levels) if levels else None),
            "battery_low": first(totals.get("battery_low"), min(levels) if levels else None),
            "battery_charged": sum(r for r in rises if r > 0),
            "battery_drained": -sum(r for r in rises if r < 0),
        },
        "sleep": parsed.get("sleep"),
        "hr": hr,
        "stress": stress,
        "battery": battery,
        "steps": steps,
        "empty": not (hr or stress or battery or steps or parsed.get("sleep") or totals.get("steps")),
    }


def from_cache(user_id: int, offset: int, now: Optional[datetime] = None) -> Optional[dict]:
    """The view if every day it needs is cached - the website's fast path."""
    now = now or clock.now_utc()
    start, end, day = window(offset, now)
    parsed = _cached(user_id, day)
    return build(parsed, start, end, _ms(now)) if parsed is not None else None


def latest_cached(user_id: int, now: Optional[datetime] = None) -> Optional[dict]:
    """
    The newest day that has something in it, among those already cached, with
    its offset: what a screen shows when today is still empty or Garmin does
    not answer. Never asks Garmin.
    """
    for offset in range(MAX_OFFSET + 1):
        view = from_cache(user_id, offset, now)
        if view is not None and not view["empty"]:
            return {**view, "offset": offset}
    return None


def load(session: Session, user_id: int, offset: int, now: Optional[datetime] = None) -> dict:
    """(worker) The view, fetching from Garmin whichever days aren't cached."""
    now = now or clock.now_utc()
    start, end, day = window(offset, now)
    parsed = _cached(user_id, day)

    if parsed is None:
        account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
        if account is None or account.disconnected_at is not None:
            raise HealthDayError("כדי לראות את היום צריך חשבון Garmin מחובר.")
        if settings.preview_mode:
            raise HealthDayError("התצוגה הפרטית לא מחוברת ל־Garmin, ולכן היום הזה עוד לא כאן.")
        if garmin_throttle.is_throttled():
            raise HealthDayError("Garmin עמוס כרגע. נסה שוב בעוד כמה דקות.")
        try:
            garmin = open_garmin(account.user_id, account.encrypted_token)
            iso = day.isoformat()
            parsed = parse_day(
                get_day_heart_rate(garmin, iso), get_day_stress(garmin, iso), get_day_steps(garmin, iso),
                get_day_totals(garmin, iso), get_day_sleep(garmin, iso),
            )
        except GarminRateLimitError:
            garmin_throttle.mark_throttled()
            raise HealthDayError("Garmin עמוס כרגע. נסה שוב בעוד כמה דקות.")
        except GarminAuthError:
            raise HealthDayError("החיבור לחשבון Garmin פג. צריך להתחבר אליו מחדש דרך הבוט או האתר.")
        except GarminRequestError:
            logger.warning("Garmin refused a health day read for user %s", user_id, exc_info=True)
            raise HealthDayError("Garmin לא החזיר את הנתונים. נסה שוב בעוד רגע.")
        _keep(user_id, day, parsed, now.astimezone(clock.LOCAL_TZ).date())

    return build(parsed, start, end, _ms(now))
