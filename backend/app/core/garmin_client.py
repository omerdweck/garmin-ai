"""
Thin wrapper around the third-party `garminconnect` library - the rest
of the app only calls the functions below and never imports
`garminconnect` directly. It's an unofficial, reverse-engineered client;
if Garmin changes something and it breaks, this is the one file that
needs fixing, not every place that touches Garmin data.

Session persistence: garminconnect's own default (a token file under
~/.garminconnect/) doesn't fit us - tokens need to live per-user in our
own DB, encrypted. Instead we use client.client.dumps()/login(tokenstore=...)
to get/restore the session as a plain JSON string, which the router layer
encrypts (via app.core.crypto) before storing and decrypts before reuse.
This module never touches encryption or the DB - it only knows about Garmin.
"""

import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from garminconnect import Garmin
from garminconnect import exercises as _exercises
from garminconnect.exceptions import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

logger = logging.getLogger(__name__)

__all__ = [
    "GarminAuthError",
    "GarminRateLimitError",
    "login_to_garmin",
    "resume_garmin_session",
    "RefreshGuard",
    "session_tokens",
    "load_tokens",
    "tokens_expire_soon",
    "get_daily_summary",
    "get_sleep_data",
    "get_hrv_data",
    "get_max_metrics",
    "get_activities",
    "get_activities_between",
    "get_exercise_sets",
    "get_activity_streams",
    "get_activity_laps",
    "get_activity_hr_zones",
    "get_watch_last_upload",
    "get_training_load",
    "get_race_predictions",
    "get_personal_records",
    "GarminRequestError",
    "upload_workout",
    "schedule_workout",
    "download_workout_fit",
    "delete_workout",
    "unschedule_workout",
    "exercise_catalog",
    "list_workouts",
    "get_workout",
    "get_day_heart_rate",
    "get_day_stress",
    "get_day_steps",
    "get_day_totals",
    "get_day_sleep",
    "get_profile_settings",
]


class GarminAuthError(Exception):
    """Raised when Garmin rejects the credentials or an existing session token."""


class GarminRateLimitError(Exception):
    """Raised when Garmin itself is throttling/blocking login attempts (HTTP 429) - not a credentials problem."""


class GarminRequestError(Exception):
    """Garmin refused a write (e.g. a workout it could not parse). Not throttling, not auth."""


def login_to_garmin(email: str, password: str) -> str:
    """
    Logs into Garmin with the user's credentials and returns an opaque
    JSON string bundling the session tokens. Callers must encrypt and
    store this string themselves - the password is never touched again
    once this call returns (login() sends it once, over HTTPS, to Garmin).
    """
    try:
        # retry_attempts=1: don't amplify load against Garmin on repeated
        # failures (bad credentials or a real outage won't fix themselves
        # by retrying immediately, and hammering their login endpoint is
        # exactly what triggers their rate limiting).
        client = Garmin(email=email, password=password, retry_attempts=1)
        client.login()
    except (GarminConnectTooManyRequestsError, GarminConnectConnectionError) as exc:
        # GarminConnectConnectionError also covers Cloudflare bot-challenge
        # blocks (HTTP 403), not just real network errors - that's Garmin
        # throttling us, not proof the credentials were checked and
        # rejected. Only a genuine GarminConnectAuthenticationError means
        # "these credentials were actually rejected".
        raise GarminRateLimitError(str(exc)) from exc
    except GarminConnectAuthenticationError as exc:
        raise GarminAuthError(str(exc)) from exc

    return client.client.dumps()


RefreshGuard = Callable[[Garmin, Callable[[], None]], None]


def resume_garmin_session(token_bundle: str, refresh_guard: Optional[RefreshGuard] = None) -> Garmin:
    """
    Restores a previously saved session from a token bundle (as returned
    by login_to_garmin) - no password involved. Garmin's client library
    auto-refreshes the underlying token if it's close to expiring.

    That refresh is why `refresh_guard` exists. Garmin answers a refresh
    with a NEW refresh token and retires the old one, but the library only
    writes the new pair back when it loaded them from a file - we hand it a
    string, so the new pair lived in memory and died with the process. The
    next load used the retired token and Garmin rejected it: that is what
    disconnected every account two or three days after it was linked.

    When given, every refresh the library makes - on load, before a request
    or after a 401 - is routed through `refresh_guard(client, refresh)`,
    which must call `refresh()` (or decide it's no longer needed) and keep
    the result. It is installed before login() because login() itself may
    refresh. services/garmin_session.py is the guard the app uses.
    """
    refresh_errors: list[str] = []
    try:
        client = Garmin(retry_attempts=1)
        _note_refresh_errors(client.client, refresh_errors)
        if refresh_guard is not None:
            inner = client.client
            original = inner._refresh_session

            def guarded_refresh() -> None:
                refresh_guard(client, original)

            inner._refresh_session = guarded_refresh
        client.login(tokenstore=token_bundle)
    except (GarminConnectTooManyRequestsError, GarminConnectConnectionError) as exc:
        # GarminConnectConnectionError also covers Cloudflare bot-challenge
        # blocks (HTTP 403), not just real network errors - that's Garmin
        # throttling us, not proof the credentials were checked and
        # rejected. Only a genuine GarminConnectAuthenticationError means
        # "these credentials were actually rejected".
        raise GarminRateLimitError(str(exc)) from exc
    except GarminConnectAuthenticationError as exc:
        if not _token_refused(exc, refresh_errors):
            raise GarminRateLimitError(f"{exc}: {exc.__cause__ or 'no usable answer'}") from exc
        raise GarminAuthError(str(exc)) from exc

    return client


def _note_refresh_errors(inner, errors: list[str]) -> None:
    """The library swallows a failed refresh and carries on with the old token; keep why it failed."""
    original = inner._refresh_di_token

    def noted() -> None:
        try:
            original()
        except Exception as exc:
            errors.append(str(exc))
            raise
        errors.clear()

    inner._refresh_di_token = noted


def _token_refused(exc: GarminConnectAuthenticationError, refresh_errors: list[str]) -> bool:
    """
    Whether Garmin really refused the stored token - the caller deletes the
    link on that. The library says "authentication" for any failure to read
    the profile: a 429, a 500, a timeout, an odd answer.
    """
    if exc.__cause__ is None:
        return "Invalid profile data" not in str(exc) and "Invalid user settings" not in str(exc)
    if "API Error 401" not in str(exc.__cause__):
        return False
    # A 401 on an old token proves nothing if renewing it failed for a
    # passing reason; the next sync tries both again.
    refused = ("refresh failed: 400", "refresh failed: 401", "No DI refresh token")
    return not refresh_errors or any(words in refresh_errors[-1] for words in refused)


def session_tokens(session: Garmin) -> str:
    """The session's current token bundle - changes whenever the library refreshes it."""
    return session.client.dumps()


def load_tokens(session: Garmin, token_bundle: str) -> None:
    """Swaps in a token bundle another process refreshed, without logging in again."""
    session.client.loads(token_bundle)


def tokens_expire_soon(session: Garmin) -> bool:
    """True when the library would refresh before its next request."""
    return session.client._token_expires_soon()


def get_daily_summary(session: Garmin, date: str) -> dict:
    """date is 'YYYY-MM-DD'. Steps, calories, HR, stress, body battery for one day."""
    return session.get_stats(date)


def measured_stress(value):
    """
    A stress level, or None when there is none. Garmin sends a negative number
    (-1, -2) for a day it could not measure; kept as it is, that number would
    pull down every average and reach the coach as a real reading.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return value


def get_sleep_data(session: Garmin, date: str) -> dict:
    """date is 'YYYY-MM-DD'. The stage breakdown lives under the 'dailySleepDTO' key."""
    return session.get_sleep_data(date)


def get_hrv_data(session: Garmin, date: str) -> dict:
    """
    date is 'YYYY-MM-DD'. The daily-level values live under 'hrvSummary'
    (lastNightAvg, status); 'hrvReadings' is a list of many readings
    through the night - intraday time-series we deliberately don't turn
    into structured columns (see DailyMetric's docstring).
    """
    return session.get_hrv_data(date)


def get_max_metrics(session: Garmin, date: str) -> list[dict]:
    """
    date is 'YYYY-MM-DD'. VO2 max / fitness age. Returns an empty list on
    days where Garmin didn't recalculate these (no qualifying activity),
    which is most days - callers must handle that, not assume a value.
    """
    return session.get_max_metrics(date)


def get_activities(session: Garmin, start: int = 0, limit: int = 20) -> list[dict]:
    """Most recent activities first. start/limit are for pagination through history."""
    return session.get_activities(start, limit)


def get_activities_between(session: Garmin, start: str, end: str) -> list[dict]:
    """Every activity whose start falls between two dates ('YYYY-MM-DD', inclusive)."""
    return session.get_activities_by_date(start, end)


def _newest_device_entry(device_map: dict) -> dict:
    """
    Garmin keys these payloads by device id, because a person can own more
    than one watch. Pick the most recently written entry rather than an
    arbitrary one, so a second device that synced days ago cannot shadow the
    watch actually in use.
    """
    if not device_map:
        return {}
    return max(device_map.values(), key=lambda d: (d or {}).get("timestamp") or 0)


def get_training_load(session: Garmin, date: str) -> dict:
    """
    Garmin's own training-load and readiness figures for one day.

    Read rather than computed. An acute:chronic ratio derived from our stored
    activity durations would be a worse version of a number Garmin already
    produces from sensor data we never see, using algorithms with years of
    validation behind them.

    Verified to be genuinely per-date, not "most recent" repeated: acute load
    varies day to day and readiness varies with it. Chronic load looks static
    within a month because it is a 28-day average - it does move across a
    longer span. That mattered before writing this, because an endpoint that
    quietly returned today's value for every date would have stamped one
    number across a whole backfill and called it history.

    Returns {} on any failure, and never raises. This is supplementary
    context; losing it must not fail a sync that is otherwise fine - including
    when Garmin throttles these two extra calls but not the core ones.
    """
    try:
        result: dict = {}

        status = session.get_training_status(date) or {}

        recent = (status.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData") or {}
        device = _newest_device_entry(recent)
        load = device.get("acuteTrainingLoadDTO") or {}
        result["acute_load"] = load.get("dailyTrainingLoadAcute")
        result["chronic_load"] = load.get("dailyTrainingLoadChronic")
        # The phrase, not the numeric trainingStatus: "RECOVERY_2" carries
        # meaning a bare 5 does not, and it is what Claude can reason about.
        result["training_status"] = device.get("trainingStatusFeedbackPhrase")

        balance = (status.get("mostRecentTrainingLoadBalance") or {}).get(
            "metricsTrainingLoadBalanceDTOMap"
        ) or {}
        result["load_balance"] = _newest_device_entry(balance).get("trainingBalanceFeedbackPhrase")

        # A list of snapshots taken through the day, so the last one written
        # is the current state - taking [0] would depend on an ordering
        # Garmin never promised.
        readiness = session.get_training_readiness(date) or []
        if isinstance(readiness, list) and readiness:
            latest = max(readiness, key=lambda r: (r or {}).get("timestamp") or "")
            result["readiness_score"] = latest.get("score")
            result["readiness_level"] = latest.get("level")
            result["recovery_time_minutes"] = latest.get("recoveryTime")

        return result
    except Exception:
        logger.debug("could not read training load for %s", date, exc_info=True)
        return {}


def get_race_predictions(session: Garmin, start: str, end: str) -> dict:
    """
    Garmin's predicted finish times for 5K, 10K, half and full marathon,
    keyed by calendar date, in seconds.

    Fetched as one ranged call for the whole sync window rather than one per
    day: the endpoint accepts a range, and turning a 30-day backfill into 30
    extra requests against an IP-rate-limited API to get data one call
    already returns would be indefensible.

    Worth storing per day rather than only the latest: the prediction moves
    as fitness moves, so the history is the progress measure. A prediction
    that has drifted a minute slower over two months says something no
    single day's figure can.

    Returns {} on any failure - supplementary context must never fail a sync.
    """
    try:
        rows = session.get_race_predictions(startdate=start, enddate=end, _type="daily")
        if not isinstance(rows, list):
            return {}
        return {
            row["calendarDate"]: {
                "5k": row.get("time5K"),
                "10k": row.get("time10K"),
                "half": row.get("timeHalfMarathon"),
                "marathon": row.get("timeMarathon"),
            }
            for row in rows
            if row.get("calendarDate")
        }
    except Exception:
        logger.debug("could not read race predictions", exc_info=True)
        return {}


def get_personal_records(session: Garmin) -> list:
    """
    Garmin's current personal records. No date argument - these are "the best
    ever", not a per-day figure.

    Returns [] on failure like the other supplementary readers: a missing
    record list must not fail a sync that otherwise worked.
    """
    try:
        records = session.get_personal_record()
        return records if isinstance(records, list) else []
    except Exception:
        logger.debug("could not read personal records", exc_info=True)
        return []


def get_watch_last_upload(session: Garmin) -> Optional[datetime]:
    """
    When the user's watch last uploaded to Garmin Connect, as an aware UTC
    datetime, or None if Garmin doesn't say.

    This is the answer to "why is my data stale?". Everything else here reads
    what Garmin already holds, and Garmin only holds what the watch has
    uploaded - so a watch that hasn't synced in two days makes our sync look
    broken when it is working perfectly.

    Deliberately swallows every exception: this is supplementary context, and
    a failure to fetch it must never take down a sync that is otherwise fine.
    """
    try:
        info = session.get_device_last_used() or {}
        # Garmin returns epoch milliseconds, UTC.
        millis = info.get("lastUsedDeviceUploadTime")
        if not millis:
            return None
        return datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
    except GarminConnectTooManyRequestsError as exc:
        raise GarminRateLimitError(str(exc)) from exc  # not about this value: everyone must stop asking
    except Exception:
        logger.debug("could not read last device upload time", exc_info=True)
        return None


def get_exercise_sets(session: Garmin, activity_id: int) -> dict:
    """
    Per-set detail for a strength workout: each set's detected exercise
    category, rep count and weight. Only meaningful for strength training -
    other activity types return an empty set list.
    """
    return session.get_activity_exercise_sets(activity_id)


def get_activity_streams(session: Garmin, activity_id: int) -> dict:
    """
    One workout second by second: Garmin's chart metrics (time, distance,
    heart rate, speed, elevation, cadence, power...) and the GPS polyline.
    Capped by Garmin at 2,000 chart points and 4,000 map points.
    """
    return session.get_activity_details(activity_id, maxchart=2000, maxpoly=4000)


def get_activity_laps(session: Garmin, activity_id: int) -> dict:
    """Laps (lapDTOs) - and for pool swims, every length inside each lap."""
    return session.get_activity_splits(activity_id)


def get_activity_hr_zones(session: Garmin, activity_id: int) -> list:
    """Seconds in each heart-rate zone, with the zone's lower bound."""
    return session.get_activity_hr_in_timezones(activity_id)


# --------------------------------------------------------------------------
# Workouts - the only place this project WRITES to someone's Garmin account.
# Every write translates the library's exceptions into ours, so the caller
# can tell "Garmin is throttling" from "Garmin rejected what we sent".
# --------------------------------------------------------------------------


def _write(call, *args):
    try:
        return call(*args)
    except GarminConnectTooManyRequestsError as exc:
        raise GarminRateLimitError(str(exc)) from exc
    except GarminConnectAuthenticationError as exc:
        raise GarminAuthError(str(exc)) from exc
    except GarminConnectConnectionError as exc:
        raise GarminRequestError(str(exc)) from exc


def upload_workout(session: Garmin, payload: dict) -> tuple[int, dict]:
    """Creates the workout in the user's Garmin library. Returns (workout id, what Garmin stored)."""
    stored = _write(session.upload_workout, payload) or {}
    workout_id = stored.get("workoutId")
    if not workout_id:
        raise GarminRequestError(f"upload returned no workoutId: {str(stored)[:200]}")
    return int(workout_id), stored


def schedule_workout(session: Garmin, workout_id: int, day: str) -> Optional[int]:
    """Puts it on the Garmin calendar for `day` ('YYYY-MM-DD'); the watch picks it up on its next sync."""
    result = _write(session.schedule_workout, workout_id, day) or {}
    scheduled = result.get("workoutScheduleId") or result.get("id")
    return int(scheduled) if scheduled else None


def unschedule_workout(session: Garmin, scheduled_id: int) -> None:
    """Takes one calendar entry off; the workout stays in the library."""
    _write(session.unschedule_workout, scheduled_id)


def download_workout_fit(session: Garmin, workout_id: int) -> bytes:
    """The workout as a .fit file, produced by Garmin itself - so it is the format the watch expects."""
    return _write(session.download_workout, workout_id)


def delete_workout(session: Garmin, workout_id: int) -> None:
    """Removes it from the library; Garmin drops its calendar entries with it."""
    _write(session.delete_workout, workout_id)


def list_workouts(session: Garmin, limit: int = 100) -> list[dict]:
    """The workouts in the user's Garmin library (read-only)."""
    return session.get_workouts(0, limit) or []


def get_workout(session: Garmin, workout_id: int) -> dict:
    """One workout, exactly as Garmin stores it (read-only)."""
    return session.get_workout_by_id(workout_id)


def exercise_catalog() -> list[dict]:
    """
    Garmin's strength-exercise catalog (~1,500 entries): each a dict with
    'name' (as the watch shows it), 'category' and 'exercise'. Static data
    shipped with the library - no request.
    """
    return list(_exercises.EXERCISES)


# --- one day, minute by minute (the health tab's "day" view) -------------------
# Read live and kept only in a short cache (services/health_day.py), never in
# the database - see DailyMetric's docstring. Errors are translated the same
# way as the writes', so the caller can tell throttling from a bad answer.


def get_day_heart_rate(session: Garmin, date: str) -> dict:
    """date is 'YYYY-MM-DD'. 'heartRateValues': [[epoch ms, bpm or None], ...], about every 2 minutes."""
    return _write(session.get_heart_rates, date)


def get_day_stress(session: Garmin, date: str) -> dict:
    """
    date is 'YYYY-MM-DD'. 'stressValuesArray': [[epoch ms, level]] every 3
    minutes (negative = not measurable, e.g. moving); and
    'bodyBatteryValuesArray': [[epoch ms, status, level, version]].
    """
    return _write(session.get_stress_data, date)


def get_day_steps(session: Garmin, date: str) -> list[dict]:
    """date is 'YYYY-MM-DD'. Steps in 15-minute buckets: [{'startGMT', 'endGMT', 'steps', ...}]."""
    return _write(session.get_steps_data, date)


def get_day_totals(session: Garmin, date: str) -> dict:
    """get_daily_summary, with errors translated like the reads above."""
    return _write(session.get_stats, date) or {}


def get_day_sleep(session: Garmin, date: str) -> dict:
    """get_sleep_data, with errors translated like the reads above."""
    return _write(session.get_sleep_data, date) or {}


def get_profile_settings(session: Garmin) -> dict:
    """The account's user settings. Callers take only the field they need; the rest is never stored."""
    return session.get_user_profile() or {}
