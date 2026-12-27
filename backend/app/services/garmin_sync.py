"""
The actual "pull data from Garmin and save it" logic, kept independent
of *how* it gets triggered - a manual endpoint calls the same function
a scheduled Celery task will call later, so nothing here needs to
change when the scheduling layer is added.
"""

import logging
import time
from datetime import date as date_type
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from garminconnect.exceptions import GarminConnectTooManyRequestsError
from sqlmodel import Session, select

from app.core import clock
from app.core.garmin_client import (
    GarminAuthError,
    GarminRateLimitError,
    Garmin,
    get_activities,
    get_activities_between,
    get_daily_summary,
    get_activity_hr_zones,
    get_activity_laps,
    get_activity_streams,
    get_exercise_sets,
    get_hrv_data,
    get_max_metrics,
    get_personal_records,
    get_profile_settings,
    get_race_predictions,
    get_sleep_data,
    get_training_load,
    get_watch_last_upload,
    measured_stress,
)
from app.services.garmin_session import open_garmin
from app.services import audit, gender
from app.models.activity import SOURCE_GARMIN, Activity
from app.models.daily_metric import DailyMetric
from app.models.garmin_account import GarminAccount
from app.models.user import User
from app.services.activity_detail import build_detail, is_current
from app.services.records import sync_personal_records
from app.services.sleep_details import apply_sleep_details

logger = logging.getLogger(__name__)


def _seconds_to_minutes(seconds) -> int | None:
    return seconds // 60 if seconds is not None else None


def _fetch_daily_payload(garmin_session: Garmin, date_str: str) -> dict:
    """
    Every Garmin call for one day, and nothing else. Split out from the
    database write so a write that has to be retried (see _upsert_daily_metric)
    can reuse what was already fetched instead of spending four more requests
    against an API that rate-limits by IP.
    """
    return {
        "summary": get_daily_summary(garmin_session, date_str),
        "sleep": get_sleep_data(garmin_session, date_str),
        "hrv": get_hrv_data(garmin_session, date_str),
        "max_metrics": get_max_metrics(garmin_session, date_str),
        # Two extra calls per day, which is a 50% increase in requests
        # against an API that rate-limits by IP. Worth it: this is the only
        # data that says whether a week was heavy or light *for this
        # person*, and get_training_load returns {} rather than raising if
        # Garmin throttles it, so the core metrics still land.
        "training": get_training_load(garmin_session, date_str),
    }


def fetch_history_day(garmin_session: Garmin, date_str: str, pause_seconds: float = 0.0) -> dict:
    """
    The calls for one *past* day, for the history import. Four instead of the
    routine six: the two training-load calls are skipped, because Garmin's
    acute/chronic figures for a day a year ago add nothing the Mini App
    can't compute from the workouts themselves - and leaving them out cuts
    the import by a third. A pause between calls keeps the import a trickle.
    """
    payload = {}
    for key, call in (
        ("summary", get_daily_summary),
        ("sleep", get_sleep_data),
        ("hrv", get_hrv_data),
        ("max_metrics", get_max_metrics),
    ):
        # Old days often have no HRV or sleep at all (an older watch, or
        # before this one was bought), and the library returns None for
        # them. The writer expects the empty shape instead.
        payload[key] = call(garmin_session, date_str) or ([] if key == "max_metrics" else {})
        if pause_seconds:
            time.sleep(pause_seconds)
    return payload


def store_history_day(session: Session, user_id: int, target_date: date_type, payload: dict) -> None:
    """Writes one imported day, with the same rules as a routine sync."""
    _upsert_daily_metric(session, user_id, target_date, payload)


def _apply_daily_metric(session: Session, user_id: int, target_date: date_type, payload: dict) -> None:
    summary = payload["summary"]
    sleep = payload["sleep"]
    hrv = payload["hrv"]
    max_metrics = payload["max_metrics"]
    training = payload.get("training") or {}

    sleep_dto = sleep.get("dailySleepDTO") or {}
    hrv_summary = hrv.get("hrvSummary") or {}
    # max_metrics is a list that's empty on most days (Garmin only
    # recalculates VO2 max after a qualifying activity).
    generic_max = (max_metrics[0].get("generic") or {}) if max_metrics else {}

    existing = session.exec(
        select(DailyMetric).where(DailyMetric.user_id == user_id, DailyMetric.date == target_date)
    ).first()
    metric = existing or DailyMetric(user_id=user_id, date=target_date)

    metric.resting_heart_rate = summary.get("restingHeartRate")
    metric.min_heart_rate = summary.get("minHeartRate")
    metric.max_heart_rate = summary.get("maxHeartRate")
    metric.steps = summary.get("totalSteps")
    # Only overwrite when Garmin actually returned a value, the same rule the
    # VO2 max and training blocks below already follow. These were assigned
    # unconditionally, so re-syncing a day Garmin has nothing for blanked
    # them - which would erase the burn side of a calorie balance the user
    # had already been shown.
    if summary.get("totalKilocalories") is not None:
        metric.total_calories = summary.get("totalKilocalories")
    if summary.get("activeKilocalories") is not None:
        metric.active_calories = summary.get("activeKilocalories")
    metric.distance_meters = summary.get("totalDistanceMeters")
    metric.floors_climbed = summary.get("floorsAscended")
    metric.avg_stress_level = measured_stress(summary.get("averageStressLevel"))
    metric.max_stress_level = measured_stress(summary.get("maxStressLevel"))
    metric.body_battery_high = summary.get("bodyBatteryHighestValue")
    metric.body_battery_low = summary.get("bodyBatteryLowestValue")
    metric.moderate_intensity_minutes = summary.get("moderateIntensityMinutes")
    metric.vigorous_intensity_minutes = summary.get("vigorousIntensityMinutes")
    # The goals behind the home screen's activity rings. dailyStepGoal is a
    # documented field of this response (garminconnect's typed DailyStats
    # models it); intensityMinutesGoal is not modelled there - the weekly
    # intensity endpoint calls its goal "weeklyGoal" - so it is read on
    # trust and may simply never arrive. Either way only a value Garmin
    # actually sent is written: a missing goal must not blank a stored one,
    # and the reader falls back to the latest known goal, then a default.
    if summary.get("dailyStepGoal") is not None:
        metric.daily_step_goal = summary.get("dailyStepGoal")
    if summary.get("intensityMinutesGoal") is not None:
        metric.intensity_minutes_goal = summary.get("intensityMinutesGoal")

    metric.sleep_duration_minutes = _seconds_to_minutes(sleep_dto.get("sleepTimeSeconds"))
    metric.deep_sleep_minutes = _seconds_to_minutes(sleep_dto.get("deepSleepSeconds"))
    metric.light_sleep_minutes = _seconds_to_minutes(sleep_dto.get("lightSleepSeconds"))
    metric.rem_sleep_minutes = _seconds_to_minutes(sleep_dto.get("remSleepSeconds"))
    metric.awake_minutes = _seconds_to_minutes(sleep_dto.get("awakeSleepSeconds"))
    metric.avg_sleep_respiration = sleep_dto.get("averageRespirationValue")
    metric.avg_sleep_stress = measured_stress(sleep_dto.get("avgSleepStress"))
    apply_sleep_details(metric, sleep)

    metric.avg_hrv = hrv_summary.get("lastNightAvg")
    metric.hrv_status = hrv_summary.get("status")

    # Only overwrite when Garmin actually returned a value - a later sync of
    # an older day must not blank out a VO2 max we already stored.
    if generic_max.get("vo2MaxPreciseValue") is not None:
        metric.vo2_max = generic_max.get("vo2MaxPreciseValue")
    if generic_max.get("fitnessAge") is not None:
        metric.fitness_age = generic_max.get("fitnessAge")

    # Only overwrite when Garmin actually returned something: an empty
    # `training` means the two extra calls failed, and blanking a value we
    # already stored would turn a transient failure into lost history.
    if training:
        metric.training_load_acute = training.get("acute_load")
        metric.training_load_chronic = training.get("chronic_load")
        metric.training_status = training.get("training_status")
        metric.load_balance = training.get("load_balance")
        metric.training_readiness_score = training.get("readiness_score")
        metric.training_readiness_level = training.get("readiness_level")
        metric.recovery_time_minutes = training.get("recovery_time_minutes")

    metric.raw_json = {
        "summary": summary,
        "sleep": sleep,
        "hrv": hrv,
        "max_metrics": max_metrics,
        "training": training,
    }
    metric.updated_at = datetime.now(timezone.utc)

    session.add(metric)


def _upsert_daily_metric(session: Session, user_id: int, target_date: date_type, payload: dict) -> None:
    """
    Write one day, committing it on its own.

    Per-day commits rather than one transaction for the whole range: a
    30-day backfill that fails on day 25 used to roll back all 24 days that
    had already succeeded, so a single bad day cost the entire month.

    The IntegrityError branch handles two syncs writing the same day at once.
    That is a normal situation, not a corner case - linking an account fires
    a quick 2-day sync *and* a 30-day backfill on purpose, and the scheduled
    run can overlap a manual one. Whoever commits second re-reads the row the
    winner wrote and updates it, reusing the already-fetched payload.
    """
    _apply_daily_metric(session, user_id, target_date, payload)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        _apply_daily_metric(session, user_id, target_date, payload)
        session.commit()


def _sync_race_predictions(
    session: Session, user_id: int, garmin_session: Garmin, days_back: int
) -> None:
    """
    One ranged call for the whole window, applied to the rows the day loop
    just wrote.

    Runs after those rows exist so it only ever updates - a prediction for a
    day we hold no metrics for has nothing to attach to, and inventing a
    DailyMetric row to carry it would put a row in the table for a day the
    user's watch recorded nothing.
    """
    end = clock.today()
    start = end - timedelta(days=days_back - 1)
    predictions = get_race_predictions(garmin_session, start.isoformat(), end.isoformat())
    if not predictions:
        return

    rows = session.exec(
        select(DailyMetric).where(
            DailyMetric.user_id == user_id,
            DailyMetric.date >= start,
        )
    ).all()

    for metric in rows:
        values = predictions.get(metric.date.isoformat())
        if not values:
            continue
        # Only overwrite on a real value, the same rule the rest of the sync
        # follows - a gap in Garmin's data must not erase what we hold.
        if values.get("5k"):
            metric.race_predict_5k_seconds = values["5k"]
        if values.get("10k"):
            metric.race_predict_10k_seconds = values["10k"]
        if values.get("half"):
            metric.race_predict_half_seconds = values["half"]
        if values.get("marathon"):
            metric.race_predict_marathon_seconds = values["marathon"]
        session.add(metric)

    session.commit()


def _sync_gender(session: Session, user_id: int, garmin_session: Garmin) -> None:
    """
    Reads the gender in the Garmin profile once, for wording and pictures.
    Only that field is kept. A failed read is simply retried on the next sync.
    """
    user = session.get(User, user_id)
    if user is None or user.gender_garmin is not None:
        return
    user.gender_garmin = gender.from_garmin(get_profile_settings(garmin_session))
    session.add(user)
    session.commit()


def _sync_activities(session: Session, user_id: int, garmin_session: Garmin, limit: int = 20) -> None:
    store_activities(session, user_id, get_activities(garmin_session, 0, limit))


def store_activities(session: Session, user_id: int, raw_activities: list[dict]) -> int:
    """
    Stores whichever of these Garmin activities aren't stored yet; returns
    how many were new. Shared by the routine sync and the history import,
    so both apply exactly the same rules.
    """
    added = 0
    for raw_activity in raw_activities:
        garmin_activity_id = raw_activity.get("activityId")
        start_time_str = raw_activity.get("startTimeLocal")
        if garmin_activity_id is None or start_time_str is None:
            continue

        # Activities don't change after the fact once recorded - if we've
        # already stored this one, there's nothing to update, just skip it.
        # Scoped to this user: an unscoped check made a second user linking
        # the same Garmin account silently receive zero activities.
        already_synced = session.exec(
            select(Activity).where(
                Activity.user_id == user_id,
                Activity.garmin_activity_id == garmin_activity_id,
            )
        ).first()
        if already_synced is not None:
            continue

        activity_type = (raw_activity.get("activityType") or {}).get("typeKey")

        session.add(
            Activity(
                user_id=user_id,
                garmin_activity_id=garmin_activity_id,
                activity_name=raw_activity.get("activityName"),
                activity_type=activity_type,
                start_time=datetime.fromisoformat(start_time_str),
                duration_seconds=raw_activity.get("duration"),
                distance_meters=raw_activity.get("distance"),
                calories=raw_activity.get("calories"),
                avg_heart_rate=raw_activity.get("averageHR"),
                max_heart_rate=raw_activity.get("maxHR"),
                steps=raw_activity.get("steps"),
                raw_json=raw_activity,
            )
        )

        # Commit each activity on its own, for the same reason the daily
        # metrics do: the "already synced?" check above can be overtaken by a
        # concurrent sync between the read and the write. Losing that race is
        # harmless - activities never change after being recorded, so the row
        # the winner wrote is the row we wanted - but it must not abort the
        # rest of the batch, which is what one shared transaction did.
        try:
            session.commit()
            added += 1
        except IntegrityError:
            session.rollback()
    return added


# How far back a deletion in Garmin Connect is noticed. A workout deleted
# there is almost always a recent mistake (the watch left running, a test
# recording); a month covers that with one request per sync.
DELETION_WINDOW_DAYS = 30


def remove_deleted_activities(session: Session, user_id: int, garmin_session: Garmin) -> int:
    """
    Removes workouts the user deleted in Garmin Connect, within the window.

    The sync only ever added: a workout deleted in Garmin stayed here for
    good - in the history, the totals and the coach's view. This compares
    the window with Garmin's own list and drops what Garmin no longer has.

    Guarded on purpose, because a wrong answer here deletes real data:
      - only Garmin-sourced rows; manual entries are never touched
      - the first day of the window is left alone (Garmin's date filter and
        our local start times can disagree at the edge)
      - if Garmin returns nothing at all while we hold several workouts in
        the window, that is far likelier an API hiccup than someone deleting
        a whole month - nothing is removed and it's logged
    Returns how many were removed.
    """
    today = clock.today()
    start = today - timedelta(days=DELETION_WINDOW_DAYS)
    remote = get_activities_between(garmin_session, start.isoformat(), today.isoformat())
    if not isinstance(remote, list):
        return 0
    remote_ids = {a.get("activityId") for a in remote if a.get("activityId") is not None}

    local = session.exec(
        select(Activity).where(
            Activity.user_id == user_id,
            Activity.source == SOURCE_GARMIN,
            Activity.garmin_activity_id.is_not(None),
            Activity.start_time >= datetime.combine(start + timedelta(days=1), datetime.min.time()),
        )
    ).all()
    if not remote_ids and len(local) > 2:
        logger.warning(
            "Garmin listed no activities for user %s while %s are stored in the window - not removing anything",
            user_id, len(local),
        )
        return 0

    gone = [a for a in local if a.garmin_activity_id not in remote_ids]
    for activity in gone:
        session.delete(activity)
    if gone:
        session.commit()
        logger.info("Removed %s activities deleted in Garmin Connect for user %s", len(gone), user_id)
    return len(gone)


def ensure_exercise_sets(session: Session, activity: Activity) -> Activity:
    """
    Lazily fills in the per-set exercise breakdown for a strength workout.

    Not done during sync: it's one extra Garmin request per activity, and
    most workouts are never opened in detail - fetching 30 of them on
    every backfill would spend rate-limit budget on data nobody looks at.
    Cached permanently once fetched, since a completed workout's sets
    can't change. A failure here is non-fatal: the caller still shows
    everything else about the workout.
    """
    if activity.exercise_sets is not None or activity.activity_type != "strength_training":
        return activity

    # A manually entered workout has no Garmin id, so there is nothing to
    # ask Garmin for - and asking with a NULL id is how this would have
    # failed. Checked on the id itself rather than on `source`, because the
    # id is what the request actually needs.
    if activity.garmin_activity_id is None:
        return activity

    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == activity.user_id)).first()
    if account is None:
        return activity

    try:
        garmin_session = open_garmin(account.user_id, account.encrypted_token)
        activity.exercise_sets = get_exercise_sets(garmin_session, activity.garmin_activity_id)
        session.add(activity)
        session.commit()
        session.refresh(activity)
    except (GarminAuthError, GarminRateLimitError):
        pass

    return activity


def sync_user_garmin_data(
    session: Session,
    user_id: int,
    days_back: int = 2,
    pause_seconds: float = 0.0,
    activity_limit: int = 20,
) -> list:
    """
    Upserts daily_metric for today and the previous `days_back - 1` days
    (re-covering yesterday too by default, since Garmin sometimes
    finalizes a day's data with a delay), plus any new activities.
    Always updates GarminAccount.last_sync_at/last_sync_error - a failed
    sync should be visible, not silent.

    `pause_seconds` spaces out the per-day requests. The routine 2-day sync
    leaves it at 0, but a 30-day backfill is ~120 requests in a burst, which
    is the kind of traffic pattern that gets an IP throttled - a small pause
    trades a slower background job for not being blocked.
    """
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
    if account is None:
        raise ValueError(f"No Garmin account linked for user {user_id}")

    try:
        garmin_session = open_garmin(account.user_id, account.encrypted_token)

        # Read this first, before pulling anything: it is what tells the user
        # whether an empty result means "nothing happened" or "your watch
        # hasn't uploaded since Tuesday". Committed immediately so the value
        # is available to the caller's message even if the pull below fails.
        watch_upload = get_watch_last_upload(garmin_session)
        if watch_upload is not None:
            account.watch_last_upload_at = watch_upload
            session.add(account)
            session.commit()

        for days_ago in range(days_back):
            target_date = clock.today() - timedelta(days=days_ago)
            payload = _fetch_daily_payload(garmin_session, target_date.isoformat())
            _upsert_daily_metric(session, user_id, target_date, payload)
            if pause_seconds:
                time.sleep(pause_seconds)

        _sync_race_predictions(session, user_id, garmin_session, days_back)
        _sync_activities(session, user_id, garmin_session, limit=activity_limit)
        # After adding, never instead of it - and never allowed to fail the
        # sync: a missed deletion is noticed on the next run.
        try:
            remove_deleted_activities(session, user_id, garmin_session)
        except Exception:
            session.rollback()
            logger.warning("Checking for deleted activities failed for user %s", user_id, exc_info=True)

        try:
            _sync_gender(session, user_id, garmin_session)
        except Exception:
            session.rollback()
            logger.info("Could not read the Garmin profile of user %s", user_id, exc_info=True)

        # Last, and its result carried back to the caller: a broken record is
        # the one thing in a sync worth an unprompted message, and only the
        # caller knows whether this run is allowed to send one.
        broken_records = sync_personal_records(
            session, user_id, get_personal_records(garmin_session)
        )
    except (GarminRateLimitError, GarminConnectTooManyRequestsError) as exc:
        # Transient - Garmin is throttling us right now, the stored
        # credentials are still fine. Keep the account, just record it.
        account.last_sync_error = str(exc)
        session.add(account)
        session.commit()
        if isinstance(exc, GarminConnectTooManyRequestsError):
            raise GarminRateLimitError(str(exc)) from exc
        raise
    except GarminAuthError as exc:
        # The stored token is definitively invalid (not throttling - Garmin
        # actually rejected it), so there's nothing a retry would fix.
        # Delete the account rather than leaving a dead link around: this
        # is what makes /start correctly offer to relink instead of saying
        # "already linked" forever, and what a caller (e.g. the Celery task)
        # uses as the signal to notify the user they need to reconnect.
        #
        # Garmin's own words go to the security log first. Deleting the row
        # takes last_sync_error with it and container logs vanish on every
        # deploy, so without this a disconnect leaves no trace of its cause.
        logger.warning("Garmin rejected the stored token of user %s: %s", user_id, exc)
        linked_at = account.linked_at
        session.delete(account)
        session.commit()
        audit.record(
            session,
            audit.GARMIN_REJECTED,
            user_id=user_id,
            detail={
                "error": str(exc)[:300],
                "linked_at": linked_at.isoformat() if linked_at else None,
            },
        )
        raise

    account.last_sync_at = datetime.now(timezone.utc)
    account.last_sync_error = None
    session.add(account)
    session.commit()

    return broken_records


def fetch_activity_detail(session: Session, activity: Activity, garmin_session: Garmin) -> Activity:
    """
    Fetches and stores the second-by-second detail of one Garmin workout
    (three requests: streams, laps, heart-rate zones), and for strength
    workouts the sets too, in the same go. Once per workout: a finished
    workout never changes, so a stored detail is never fetched again -
    unless older code built it (activity_detail.DETAIL_VERSION).

    Garmin errors are left to the caller - the Celery task turns throttling
    into the shared back-off switch.
    """
    if is_current(activity.detail) or activity.garmin_activity_id is None:
        return activity
    from app.services.workout_stats import dashboard_sport

    gid = activity.garmin_activity_id
    streams = get_activity_streams(garmin_session, gid)
    laps = get_activity_laps(garmin_session, gid)
    try:
        zones = get_activity_hr_zones(garmin_session, gid)
    except Exception:
        # Zones are the least important part: a workout without a heart-rate
        # strap still deserves its map and splits.
        logger.info("No heart-rate zones for activity %s", gid, exc_info=True)
        zones = []
    if activity.activity_type == "strength_training" and activity.exercise_sets is None:
        activity.exercise_sets = get_exercise_sets(garmin_session, gid)

    activity.detail = build_detail(streams, laps, zones, dashboard_sport(activity.activity_type))
    activity.detail_fetched_at = datetime.now(timezone.utc)
    session.add(activity)
    session.commit()
    session.refresh(activity)
    return activity
