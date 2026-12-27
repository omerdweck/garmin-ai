"""
Celery task definitions - thin wrappers around app.services.garmin_sync
that add task-queue behavior (retries, being callable via .delay()).
The actual sync logic stays in the service layer and knows nothing
about Celery; this file only knows "how do I turn that logic into
something Celery can schedule/queue/retry".
"""

import logging
from contextlib import contextmanager
from typing import Optional
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_
from sqlmodel import Session, select

from app.core import clock
from app.celery_app import celery_app
from app.core.claude_client import (
    ClaudeAuthError,
    ClaudeNotConfiguredError,
    ClaudeOutOfCreditError,
    generate_daily_summary,
    generate_weekly_summary,
)
from app.core.config import settings
from app.core.email import EmailNotConfiguredError, send_email
from app.core.garmin_client import (
    GarminAuthError,
    GarminRateLimitError,
    GarminRequestError,
    get_watch_last_upload,
)
from app.services.garmin_session import open_garmin
from app.core.telegram_client import send_telegram_document, send_telegram_message
from app.db.session import engine
from app.models.garmin_account import GarminAccount
from app.models import notification as notification_kinds
from app.models.plan_session import week_index
from app.models.coach_event import CoachEvent
from app.models.program_review import WAITING
from app.models.training_program import ACTIVE, TrainingProgram
from app.models.user import User
from app.models.web_auth import SIGNUP_PENDING, WebSignup
from app.services.calorie_tracking import (
    ABANDON_AFTER_DAYS,
    consumed_on,
    days_since_last_entry,
)
from app.services.garmin_sync import sync_user_garmin_data
from app.services import anomalies
from app.services import anomaly_message  # noqa: F401 - registers the alert composer
from app.services.coach_events import deliver as deliver_coach_event
from app.services.garmin_throttle import is_throttled as garmin_is_throttled
from app.services.garmin_throttle import mark_throttled as mark_garmin_throttled
from app.services.post_workout import (
    fresh_activities_since,
    latest_garmin_activity_id,
    record_post_workout_events,
    waits_for_detail,
)
from app.services.records import format_broken_records
from app.services import training_program, weekly_review, workout_log
from app.services.weekly_report import build_weekly_facts, format_weekly_facts
from app.services import workouts as workout_service
from app.services.sync_lock import release as release_sync_lock
from app.services.sync_lock import user_sync_lock
from app.services.sync_lock import named_lock
from app.services.usage_limits import limit_reached
from app.services import health_day, history_import
from app.services import notifications
from app.services.delivery import notify
from app.models.history_import import STATUS_PAUSED, HistoryImport
from app.services.metrics_view import (
    WATCH_STALE_HOURS,
    format_metrics_snapshot,
    format_watch_sync_line,
)

logger = logging.getLogger(__name__)

def _warn_if_watch_stale(session: Session, user: User) -> None:
    """
    One warning per staleness episode, sent from the scheduled sync.

    "Episode" rather than "run" is the whole point: the schedule fires twice
    a day, so a per-run warning would send fourteen identical messages over a
    forgotten week. Comparing the last warning against the last upload means
    the counter resets by itself the moment the watch syncs again.
    """
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).first()
    if account is None or account.watch_last_upload_at is None:
        return

    stamp = account.watch_last_upload_at
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)

    if datetime.now(timezone.utc) - stamp < timedelta(hours=WATCH_STALE_HOURS):
        return

    already = account.watch_stale_notified_at
    if already is not None:
        if already.tzinfo is None:
            already = already.replace(tzinfo=timezone.utc)
        if already > stamp:
            return  # already warned about this same episode

    text = format_watch_sync_line(session, user.id).strip()
    # Keyed by the upload it is about: one warning per episode, as above.
    notify(session, user, text, kind=notification_kinds.KIND_WATCH, source_key=f"watch_stale:{stamp.isoformat()}")
    account.watch_stale_notified_at = datetime.now(timezone.utc)
    session.add(account)
    session.commit()


# Hard ceilings per task. A Garmin call that never returns used to hold a
# worker process forever; now the soft limit raises inside the task (so it
# can clean up) and the hard limit kills it outright shortly after.
SYNC_SOFT_LIMIT, SYNC_HARD_LIMIT = 240, 300
BACKFILL_SOFT_LIMIT, BACKFILL_HARD_LIMIT = 900, 960
SUMMARY_SOFT_LIMIT, SUMMARY_HARD_LIMIT = 150, 180
SMALL_SOFT_LIMIT, SMALL_HARD_LIMIT = 60, 90
# A sync, a summary and sometimes a new phase's week, one after the other.
SATURDAY_SOFT_LIMIT, SATURDAY_HARD_LIMIT = 600, 660
SATURDAY_CATCH_UP_HOUR = 7  # on Sunday

# The sync lock outlives the hard limit, so it can never expire while the
# sync holding it is still running.
SYNC_LOCK_SECONDS = BACKFILL_HARD_LIMIT + 60


# acks_late: the message is acknowledged after the task finishes rather than
# when it starts, so a sync whose worker dies mid-way is delivered again.
# Safe only because a sync is an upsert - running it twice changes nothing.
# Never set on tasks that send messages: there a redelivery is a duplicate.
@celery_app.task(
    bind=True,
    max_retries=3,
    default_retry_delay=300,
    acks_late=True,
    soft_time_limit=SYNC_SOFT_LIMIT,
    time_limit=SYNC_HARD_LIMIT,
)
def sync_one_user_task(self, user_id: int, notify_on_success: bool = False) -> None:
    lock = user_sync_lock(user_id, SYNC_LOCK_SECONDS)
    if not lock.acquire(blocking=False):
        if notify_on_success:
            # The user pressed 🔄 while another sync of theirs is running.
            # Waiting for it, then reporting, beats both a second parallel
            # sync and a "try again later" they would have to act on.
            raise self.retry(countdown=20, max_retries=6)
        return  # scheduled run: the sync already in progress covers it
    try:
        _sync_one_user(self, user_id, notify_on_success)
    finally:
        release_sync_lock(lock)


def _sync_one_user(self, user_id: int, notify_on_success: bool = False) -> None:
    """
    One task per user - if one person's sync fails (expired token,
    Garmin temporarily down), it doesn't block or fail anyone else's,
    and Celery can retry just this task instead of redoing everyone.
    A fresh session is opened here rather than reusing a FastAPI request's
    session, since this task runs in a separate worker process with no
    request in progress at all.

    `notify_on_success` is set by the user-initiated paths (the 🔄 button,
    /sync) and left off for the twice-daily scheduled run. Without it a
    manual sync gave the user a "started in background" message and then
    permanent silence, which is indistinguishable from being stuck - while
    turning it on unconditionally would mean an unprompted message twice a
    day from the scheduler.
    """
    with Session(engine) as session:
        # Read before syncing so the message can tell "the watch uploaded
        # something new" apart from "nothing has arrived since last time".
        # Without that distinction a user who follows the instruction gets
        # the identical warning back and concludes the bot is broken.
        account_before = session.exec(
            select(GarminAccount).where(GarminAccount.user_id == user_id)
        ).first()
        upload_before = account_before.watch_last_upload_at if account_before else None
        # Everything with a higher id after the sync is a workout it brought in.
        last_activity_before = latest_garmin_activity_id(session, user_id)

        try:
            broken_records = sync_user_garmin_data(session=session, user_id=user_id)
        except GarminRateLimitError as exc:
            mark_garmin_throttled()
            user = session.get(User, user_id)
            if notify_on_success and user is not None and user.telegram_chat_id is not None:
                send_telegram_message(
                    user.telegram_chat_id,
                    "⏳ גרמין מגבילים כרגע את הבקשות. אנסה שוב אוטומטית בעוד כמה דקות.",
                )
            # Garmin is throttling, not a real failure - back off and retry later.
            raise self.retry(exc=exc, countdown=300)
        except GarminAuthError:
            # sync_user_garmin_data already deleted the now-invalid
            # GarminAccount (retrying wouldn't fix a genuinely rejected
            # token). If this user has a Telegram chat, tell them so they
            # aren't left silently un-synced until they happen to notice -
            # this fires for both a manual /sync and the scheduled sync.
            user = session.get(User, user_id)
            if user is not None:
                text = garmin_expired_text(user)
                notify(
                    session, user, text, kind=notification_kinds.KIND_ACCOUNT,
                    source_key=f"garmin_auth:{clock.today().isoformat()}",
                )
            return

        # The website's day view keeps a copy of today for a while; whoever
        # asked for this sync (the bot, the page, the schedule), it is old now.
        health_day.forget(user_id)

        user = session.get(User, user_id)
        if user is None:
            return
        # No Telegram check here: post-workout messages, records, anomaly
        # alerts and the stale-watch warning are about the user, and reach
        # whichever channels they have (services/delivery.py). Only the
        # "sync done" reply at the very end needs a chat to answer in.

        # Before the notify_on_success split, deliberately: a new personal
        # record is worth telling someone about whether they pressed sync or
        # the scheduler found it. It is also self-limiting - it can only fire
        # on the one run that first sees the better number, so it cannot
        # become the twice-daily noise the silent-scheduled-run rule exists
        # to prevent.
        # A fresh workout gets its own message - and new records go inside
        # it rather than as a second message right next to it.
        new_workouts = fresh_activities_since(session, user_id, last_activity_before)
        workout_log.evaluate_pending(session, user_id)
        # The workout page's data, fetched now rather than when the workout is
        # first opened - the most likely moment to open it is right after the
        # post-workout message arrives.
        for workout in new_workouts[:5]:
            fetch_activity_detail_task.apply_async(args=[workout.id], countdown=5)
        if new_workouts and user.notify_post_workout:
            for event in record_post_workout_events(session, user, new_workouts, broken_records):
                deliver_coach_event_task.delay(event.id)
            broken_records = []

        if broken_records:
            text = format_broken_records(broken_records)
            # The record itself is the key: the same number cannot be broken twice.
            key = "|".join(
                f"{r.get('sport')}:{r.get('record_type')}:{r.get('value')}" for r in broken_records
            )
            notify(
                session, user, text, kind=notification_kinds.KIND_RECORD, source_key=f"records:{key}",
                link=notifications.tab_link("records"),
            )

        # Anomalies are checked on every sync - it is a few queries over data
        # already stored - and announced through the same pipeline, which
        # applies the user's switch and the one-per-day limit. A failure here
        # must never fail the sync that already succeeded.
        try:
            alert_event = anomalies.check_user(session, user_id)
        except Exception:
            session.rollback()
            logger.exception("Anomaly check failed for user %s", user_id)
            alert_event = None
        if alert_event is not None:
            deliver_coach_event_task.delay(alert_event.id)

        if not notify_on_success:
            # Scheduled run: normally silent. The one thing worth an
            # unprompted message is a watch that hasn't uploaded, because
            # that is the only cause of stale data the user can actually fix
            # - and staying quiet leaves them believing the bot is broken.
            _warn_if_watch_stale(session, user)
            return

        if user.telegram_chat_id is None:
            # The 🔄 button lives in the bot; the website shows sync results
            # on its own page rather than as a message.
            return

        # Send the refreshed numbers rather than a bare "done": the reason
        # to press sync is to see current data, so making the user tap a
        # second button for it is a pointless extra step. The watch line goes
        # first: if it is stale, it explains everything below it.
        account_after = session.exec(
            select(GarminAccount).where(GarminAccount.user_id == user_id)
        ).first()
        upload_after = account_after.watch_last_upload_at if account_after else None
        nothing_new = upload_before is not None and upload_before == upload_after

        send_telegram_message(
            user.telegram_chat_id,
            format_watch_sync_line(session, user_id, unchanged_since_last_try=nothing_new)
            + "✅ *הסנכרון הושלם*\n\n"
            + format_metrics_snapshot(session, user_id),
        )


SYNC_STAGGER_SECONDS = 8

# How often a post-workout message looks again for the laps it waits for.
DETAIL_CHECK_SECONDS = 45

# How much history to pull when a user first links. A month gives the AI
# coach real trends to reason about ("compared to last week...") instead of
# the two days the routine sync would leave it with, and is far enough back
# to pick up a VO2 max reading (Garmin only recalculates that after a
# qualifying activity, so recent days are often empty).
BACKFILL_DAYS = 30


@celery_app.task(
    bind=True,
    max_retries=2,
    default_retry_delay=600,
    acks_late=True,
    soft_time_limit=BACKFILL_SOFT_LIMIT,
    time_limit=BACKFILL_HARD_LIMIT,
)
def backfill_user_history_task(self, user_id: int, days: int = BACKFILL_DAYS) -> None:
    lock = user_sync_lock(user_id, SYNC_LOCK_SECONDS)
    if not lock.acquire(blocking=False):
        # Linking starts the quick sync and the backfill together, so this is
        # the normal case, not an edge one: wait for the quick sync to finish.
        # Skipping would silently lose the month of history.
        raise self.retry(countdown=45, max_retries=8)
    try:
        _backfill_user_history(self, user_id, days)
    finally:
        release_sync_lock(lock)


def _backfill_user_history(self, user_id: int, days: int = BACKFILL_DAYS) -> None:
    """
    One-time deeper sync, run right after a user links their account.
    Paced at one request-group per second: 30 days is ~120 Garmin calls,
    and firing those as fast as possible is exactly what gets an IP
    throttled.
    """
    with Session(engine) as session:
        try:
            # Return value ignored on purpose: on a first link every record
            # is a first sight, which _apply_records stores without reporting.
            sync_user_garmin_data(
                session=session,
                user_id=user_id,
                days_back=days,
                pause_seconds=1.0,
                activity_limit=50,
            )
        except GarminRateLimitError as exc:
            raise self.retry(exc=exc, countdown=900)
        except GarminAuthError:
            # Token already invalidated and the user already notified by the
            # regular sync path - nothing useful to add here.
            return


# --- One workout, second by second -------------------------------------------
# Run right after a sync finds a new workout, and when the Mini App opens a
# workout that doesn't have it yet. The Redis key is set by whoever enqueues
# (so a page opened twice asks once) and cleared here when done.

DETAIL_PENDING_KEY = "activity-detail-pending:{}"
DETAIL_PENDING_SECONDS = 180


def detail_pending_key(activity_id: int) -> str:
    return DETAIL_PENDING_KEY.format(activity_id)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def fetch_activity_detail_task(activity_id: int) -> None:
    from garminconnect.exceptions import GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

    from app.models.activity import Activity
    from app.services.activity_detail import is_current
    from app.services.garmin_sync import fetch_activity_detail
    from app.services.sync_lock import _redis

    try:
        if garmin_is_throttled():
            return
        with Session(engine) as session:
            activity = session.get(Activity, activity_id)
            if activity is None or is_current(activity.detail) or activity.garmin_activity_id is None:
                return
            account = session.exec(
                select(GarminAccount).where(GarminAccount.user_id == activity.user_id)
            ).first()
            if account is None or account.disconnected_at is not None:
                return
            try:
                garmin = open_garmin(account.user_id, account.encrypted_token)
                fetch_activity_detail(session, activity, garmin)
                workout_log.evaluate_safely(session, activity)  # now with its laps
            except (GarminRateLimitError, GarminConnectTooManyRequestsError):
                mark_garmin_throttled()
            except (GarminAuthError, GarminConnectAuthenticationError):
                # The routine sync handles a rejected login and tells the user.
                pass
            except Exception:
                session.rollback()
                logger.exception("Fetching detail for activity %s failed", activity_id)
    finally:
        try:
            _redis().delete(detail_pending_key(activity_id))
        except Exception:
            pass


# --- The one-time import of each user's past year ---------------------------
# Runs every 10 minutes all day; does nothing outside the night window. One
# chunk at a time for the whole server (the global lock), because the point
# is a trickle of requests from this IP, not one trickle per user.


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def dispatch_history_import() -> None:
    if settings.history_import_scope == "off":
        return
    if not history_import.in_night_window(
        clock.now_local().hour, settings.history_import_start_hour, settings.history_import_end_hour
    ):
        return
    if garmin_is_throttled():
        return
    with Session(engine) as session:
        user_ids = history_import.eligible_user_ids(
            session, settings.history_import_scope, settings.admin_chat_id
        )
        for user_id in user_ids:
            history_import.ensure_import(session, user_id, clock.today(), settings.history_import_days)
        history_import.resume_paused(session, user_ids)
        next_user = history_import.next_user_to_import(session, user_ids)
    if next_user is not None:
        import_history_chunk_task.delay(next_user)


@celery_app.task(soft_time_limit=BACKFILL_SOFT_LIMIT, time_limit=BACKFILL_HARD_LIMIT)
def import_history_chunk_task(user_id: int) -> None:
    job_lock = named_lock("history-import", BACKFILL_HARD_LIMIT + 60)
    if not job_lock.acquire(blocking=False):
        return  # the previous chunk is still running; the next tick tries again
    try:
        user_lock = user_sync_lock(user_id, SYNC_LOCK_SECONDS)
        if not user_lock.acquire(blocking=False):
            return  # this user's sync is running; never two writers at once
        try:
            _import_history_chunk(user_id)
        finally:
            release_sync_lock(user_lock)
    finally:
        release_sync_lock(job_lock)


def _import_history_chunk(user_id: int) -> None:
    with Session(engine) as session:
        record = session.exec(select(HistoryImport).where(HistoryImport.user_id == user_id)).first()
        account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
        if record is None or account is None or account.disconnected_at is not None:
            return
        try:
            garmin_session = open_garmin(account.user_id, account.encrypted_token)
            history_import.run_chunk(
                session,
                record,
                garmin_session,
                chunk_days=settings.history_import_chunk_days,
                pause_seconds=settings.history_import_pause_seconds,
            )
        except (GarminRateLimitError, history_import.ImportThrottled):
            # Everyone's Garmin traffic shares this switch: the routine syncs
            # and upload checks back off too, and the import waits it out.
            mark_garmin_throttled()
        except GarminAuthError:
            record.status = STATUS_PAUSED
            session.add(record)
            session.commit()


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def sync_all_linked_accounts() -> None:
    """
    Runs on Beat's daily schedule. Fans out: for every linked Garmin
    account, enqueues a separate sync_one_user_task instead of looping
    and doing the work directly here - that's what gives each user
    isolation and independent retries.

    Each task is staggered SYNC_STAGGER_SECONDS apart (via countdown, not
    just enqueue order - the worker's concurrency would otherwise still
    run several at once) rather than fired all at the same instant.
    In production, every user's Garmin login goes out from the same
    server IP - a burst of N simultaneous logins from one IP is exactly
    the pattern Garmin's anti-abuse system rate-limits, even though no
    single user did anything wrong.
    """
    with Session(engine) as session:
        # Disconnected accounts keep their token so reconnecting is easy,
        # but must not be synced - the user asked us to stop.
        user_ids = session.exec(
            select(GarminAccount.user_id).where(GarminAccount.disconnected_at.is_(None))
        ).all()

    for index, user_id in enumerate(user_ids):
        sync_one_user_task.apply_async(args=[user_id], countdown=index * SYNC_STAGGER_SECONDS)


@celery_app.task(bind=True, max_retries=2, default_retry_delay=120, soft_time_limit=SUMMARY_SOFT_LIMIT, time_limit=SUMMARY_HARD_LIMIT)
def send_daily_summary_task(self, user_id: int) -> None:
    """One user's end-of-day summary. Separate task per user for the same
    isolation reason as the sync fan-out: one failed Claude call or blocked
    chat must not stop everyone else's summary."""
    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None:
            return
        if limit_reached(session, user):
            logger.warning("Daily summary skipped for user %s - their monthly limit is reached", user_id)
            return

        try:
            summary = generate_daily_summary(session, user)
        except (ClaudeNotConfiguredError, ClaudeAuthError, ClaudeOutOfCreditError) as exc:
            # None of these get better by trying again: a missing or
            # rejected key and an empty credit balance all need a human.
            # Retrying just burns queue slots until it gives up.
            logger.warning("Daily summary skipped for user %s - %s", user_id, type(exc).__name__)
            return
        except Exception as exc:
            logger.exception("Daily summary generation failed for user %s", user_id)
            raise self.retry(exc=exc)

        # None means there was genuinely nothing to summarize - better to
        # stay quiet than to send an empty-handed daily message.
        if summary:
            notify(
                session, user, summary, kind=notification_kinds.KIND_DAILY_SUMMARY,
                source_key=f"daily_summary:{clock.today().isoformat()}", link=notifications.tab_link("today"),
            )


@celery_app.task(bind=True, max_retries=2, default_retry_delay=120, soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def send_calorie_reminder_task(self, user_id: int) -> None:
    """
    One user's nudge to log what they ate - or, after a long enough silence,
    the offer to stop being nudged.

    The abandonment check lives here rather than in a separate job because
    the two are mutually exclusive: someone who has not logged in five days
    should be asked whether to stop, not reminded for the sixth time.
    """
    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None:
            return
        if user.daily_calorie_target is None:
            # Turned tracking off between the dispatch and now.
            return

        silent_days = days_since_last_entry(session, user.id)

        if silent_days is not None and silent_days >= ABANDON_AFTER_DAYS:
            # Asked once per episode, not once per reminder. Comparing the
            # prompt against the last entry - the same shape as the stale
            # watch warning - means the counter resets by itself the moment
            # the user logs something again.
            if user.calorie_abandon_prompted_at is not None:
                return

            text = (
                f"🍽 *לא רשמת קלוריות כבר {silent_days} ימים*\n\n"
                "אם המעקב לא מסתדר לך - אפשר לכבות אותו, והרישומים יישמרו.\n"
                "אם כן, פשוט תמשיך להזין ואפסיק לשאול 🙂\n\n"
                "לכיבוי: 🍽 קלוריות ← ⚙️ הגדרות מעקב"
            )
            notify(
                session, user, text, kind=notification_kinds.KIND_REMINDER,
                source_key=f"calorie_abandon:{clock.today().isoformat()}",
            )
            user.calorie_abandon_prompted_at = datetime.now(timezone.utc)
            session.add(user)
            session.commit()
            return

        consumed = consumed_on(session, user.id)
        target = user.daily_calorie_target
        if consumed:
            body = (
                f"🍽 עד עכשיו רשמת *{consumed:,}* מתוך *{target:,}* קלוריות.\n"
                "אכלת עוד משהו? לחץ 🍽 קלוריות ← ➕ הוספת ארוחה"
            )
        else:
            body = (
                f"🍽 *תזכורת* - עוד לא רשמת קלוריות היום.\n"
                f"היעד שלך: *{target:,}*\n\n"
                "לחץ 🍽 קלוריות ← ➕ הוספת ארוחה"
            )
        # Up to three a day, one per reminder hour - the hour tells them apart.
        notify(
            session, user, body, kind=notification_kinds.KIND_REMINDER,
            source_key=f"calorie_reminder:{clock.today().isoformat()}:{clock.now_local().hour}",
        )


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def dispatch_calorie_reminders() -> None:
    """
    Hourly fan-out, same shape as dispatch_daily_summaries.

    A user can have up to three reminder hours, so the same person may be
    selected by three different hourly runs - which is the point, and is why
    the hour is matched against any of the three columns rather than one.
    """
    current_hour = clock.now_local().hour

    with Session(engine) as session:
        user_ids = session.exec(
            select(User.id).where(
                User.daily_calorie_target.is_not(None),
                or_(
                    User.calorie_reminder_hour_1 == current_hour,
                    User.calorie_reminder_hour_2 == current_hour,
                    User.calorie_reminder_hour_3 == current_hour,
                ),
            )
        ).all()

    for index, user_id in enumerate(user_ids):
        send_calorie_reminder_task.apply_async(args=[user_id], countdown=index * 5)


@celery_app.task(bind=True, max_retries=2, default_retry_delay=300, soft_time_limit=SUMMARY_SOFT_LIMIT, time_limit=SUMMARY_HARD_LIMIT)
def send_weekly_summary_task(self, user_id: int) -> None:
    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None:
            return
        if limit_reached(session, user):
            logger.warning("Weekly summary skipped for user %s - their monthly limit is reached", user_id)
            return
        try:
            summary = generate_weekly_summary(session, user)
        except (ClaudeNotConfiguredError, ClaudeAuthError, ClaudeOutOfCreditError) as exc:
            # None of these improve by retrying - a missing key, a rejected
            # one and an empty balance all need a human.
            logger.warning("Weekly summary skipped for user %s - %s", user_id, type(exc).__name__)
            return
        except Exception as exc:
            logger.exception("Weekly summary failed for user %s", user_id)
            raise self.retry(exc=exc)

        # None means the week was genuinely empty - better silence than a
        # summary of nothing.
        if summary:
            notify(
                session, user, summary, kind=notification_kinds.KIND_WEEKLY_REPORT,
                source_key=f"weekly_report:{clock.today().isoformat()}", link=notifications.tab_link("workouts"),
            )


def _summary_for_saturday(session: Session, user: User) -> Optional[str]:
    """The weekly summary; without the AI, its numbers alone."""
    if settings.is_claude_configured and not limit_reached(session, user):
        try:
            return generate_weekly_summary(session, user, on_program=True)
        except Exception:
            session.rollback()
            logger.exception("Weekly summary failed for user %s; sending the numbers", user.id)
    facts = build_weekly_facts(session, user.id)
    return format_weekly_facts(facts) if facts["workouts"]["this_week"]["count"] else None


@celery_app.task(soft_time_limit=SATURDAY_SOFT_LIMIT, time_limit=SATURDAY_HARD_LIMIT)
def saturday_review_task(user_id: int) -> None:
    """
    For an athlete with a program: a sync, the week's summary, and next week.
    Never retried as a whole: a second run would send the summary again. Each
    part has its own way of going on without the AI or without Garmin.
    """
    today = clock.today()
    with Session(engine) as session:
        user = session.get(User, user_id)
        program = weekly_review.program_of(session, user) if user else None
        if program is None:
            return
        key = f"weekly_report:{today.isoformat()}"
        if notifications.was_recorded(session, user_id, key):
            return  # delivered already: the queue handed it over twice
        _sync_before_review(session, user_id)
        summary = _summary_for_saturday(session, user)
        week, rows = weekly_review.prepare_week(session, user, program)
        review = weekly_review.review_week(session, program, week, rows) if week else None
        proposal = review if review and review.status == WAITING else None
        parts = [
            summary, weekly_review.week_text(week, rows) if week else weekly_review.FINISHED,
            review.text if review and not proposal else None,
        ]
        notify(
            session, user, "\n\n".join(p for p in parts if p), kind=notification_kinds.KIND_WEEKLY_REPORT,
            source_key=key, link=notifications.tab_link("workouts"),
        )
        if proposal:
            notify(
                session, user, proposal.text, kind=notification_kinds.KIND_WEEKLY_REPORT,
                source_key=f"program_review:{proposal.id}", reply_markup=weekly_review.review_keyboard(proposal),
            )


def _sync_before_review(session: Session, user_id: int) -> None:
    """Today's workout counts too. Skipped when a sync just ran, and never in the way of the review."""
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
    if account is None or garmin_is_throttled():
        return
    synced = account.last_sync_at
    if synced and clock.now_utc() - synced.replace(tzinfo=timezone.utc) < timedelta(hours=1):
        return
    lock = user_sync_lock(user_id, SYNC_LOCK_SECONDS)
    if not lock.acquire(blocking=False):
        return
    try:
        sync_user_garmin_data(session=session, user_id=user_id)
        workout_log.evaluate_pending(session, user_id)
    except Exception:
        session.rollback()
        logger.warning("No sync before the weekly review of user %s", user_id, exc_info=True)
    finally:
        release_sync_lock(lock)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def dispatch_weekly_summaries() -> None:
    """
    Hourly, matching both the weekday and the hour.

    Same static-schedule shape as the daily summaries: one beat entry
    regardless of when individual users choose, because Beat wakes hourly
    anyway and a per-user schedule would have to be rebuilt on every change.
    """
    now = clock.now_local()
    weekday = week_index(now)

    with Session(engine) as session:
        # A program's week turns on Saturday, whatever day was chosen for the
        # summary - and next week is prepared even with no AI.
        on_program = {
            u.id: u.weekly_summary_hour
            for u in session.exec(
                select(User).join(GarminAccount, GarminAccount.user_id == User.id)
                .join(TrainingProgram, TrainingProgram.user_id == User.id)
                .where(TrainingProgram.status == ACTIVE, GarminAccount.disconnected_at.is_(None))
            ).all()
            if workout_log.checks_open(u.telegram_chat_id)
        }
        if weekday == weekly_review.SATURDAY:
            for index, (user_id, hour) in enumerate(on_program.items()):
                if now.hour == (weekly_review.DEFAULT_HOUR if hour is None else hour):
                    saturday_review_task.apply_async(args=[user_id], countdown=index * 5)

        elif weekday == 0 and now.hour == SATURDAY_CATCH_UP_HOUR:
            for user_id in on_program:
                if weekly_review.was_missed(session, training_program.active(session, user_id)):
                    saturday_review_task.delay(user_id)

        if not settings.is_claude_configured:
            logger.info("Skipping weekly summaries - ANTHROPIC_API_KEY is not configured")
            return
        user_ids = [
            user_id for user_id in session.exec(
                select(User.id)
                .join(GarminAccount, GarminAccount.user_id == User.id)
                .where(
                    User.weekly_summary_day == weekday,
                    User.weekly_summary_hour == now.hour,
                    GarminAccount.disconnected_at.is_(None),
                )
            ).all() if user_id not in on_program
        ]

    for index, user_id in enumerate(user_ids):
        send_weekly_summary_task.apply_async(args=[user_id], countdown=index * 5)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def dispatch_daily_summaries() -> None:
    """
    Runs hourly from Beat and fans out to whoever asked for a summary at
    *this* hour. Scheduling per-user times this way (rather than one Beat
    entry per possible hour) keeps the schedule static while letting each
    user pick their own time and change it whenever they want.
    """
    if not settings.is_claude_configured:
        logger.info("Skipping daily summaries - ANTHROPIC_API_KEY is not configured")
        return

    current_hour = clock.now_local().hour

    with Session(engine) as session:
        user_ids = session.exec(
            select(User.id)
            .join(GarminAccount, GarminAccount.user_id == User.id)
            .where(
                User.daily_summary_hour == current_hour,
                # Same reason as the sync fan-out: a disconnected user
                # asked us to stop, so no unprompted daily message either.
                GarminAccount.disconnected_at.is_(None),
            )
        ).all()

    for index, user_id in enumerate(user_ids):
        send_daily_summary_task.apply_async(args=[user_id], countdown=index * 5)


@celery_app.task(
    bind=True,
    max_retries=3,
    default_retry_delay=120,
    soft_time_limit=SUMMARY_SOFT_LIMIT,
    time_limit=SUMMARY_HARD_LIMIT,
)
def deliver_coach_event_task(self, event_id: int) -> None:
    """
    Sends one coach event. Every rule about whether it should be sent lives
    in services/coach_events.deliver; this only adds the retry. A failure
    leaves the event pending, so the retry picks it up where it stopped.
    """
    with Session(engine) as session:
        if waits_for_detail(session, session.get(CoachEvent, event_id)):
            # A new task, not a retry: waiting is not one of the failures counted.
            deliver_coach_event_task.apply_async(args=[event_id], countdown=DETAIL_CHECK_SECONDS)
            return
        try:
            outcome = deliver_coach_event(session, event_id)
        except (ClaudeNotConfiguredError, ClaudeAuthError, ClaudeOutOfCreditError) as exc:
            logger.warning("Coach event %s not delivered - %s", event_id, type(exc).__name__)
            return
        except Exception as exc:
            logger.exception("Coach event %s failed", event_id)
            raise self.retry(exc=exc)
    logger.info("Coach event %s: %s", event_id, outcome)


@celery_app.task(bind=True, max_retries=4, default_retry_delay=60, soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def send_email_task(self, to: str, subject: str, body: str) -> None:
    """
    The website's emails (services/web_emails.py). Queued by the API process
    so a page never waits on SMTP, and retried here: a verification or reset
    link that silently never arrives is a user locked out.
    """
    try:
        send_email(to=to, subject=subject, body=body)
    except EmailNotConfiguredError:
        # Retrying cannot conjure credentials. Loud, because a website with
        # no mail cannot verify anyone.
        logger.error("Website email not sent - SMTP is not configured (subject: %s)", subject)
    except Exception as exc:
        logger.warning("Email send failed (subject: %s) - retrying", subject, exc_info=True)
        raise self.retry(exc=exc)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def notify_user_of_web_login_task(user_id: int) -> None:
    """
    A Telegram member's account just gained a website login: say so in their
    own chat, with a button that removes it. If someone else got hold of the
    bot's link, this is where the real owner finds out.
    """
    from app.bot.web_link import undo_keyboard, web_login_added_text

    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None or user.telegram_chat_id is None or user.email is None:
            return
        chat_id, email = user.telegram_chat_id, user.email
    send_telegram_message(chat_id, web_login_added_text(email), markdown=False, reply_markup=undo_keyboard())


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def notify_admin_of_web_signup_task(signup_id: int) -> None:
    """A website signup just verified its email: the owner's phone hears of it, and approves it on the dashboard."""
    from app.services import admin_reports, incidents, web_auth

    with Session(engine) as session:
        signup = session.get(WebSignup, signup_id)
        if signup is None or signup.status != SIGNUP_PENDING:
            return
        waiting = len(web_auth.pending_signups(session))
        incidents.push_admins(
            session, f"🌐 בקשת הצטרפות מהאתר: {signup.display_name}. ממתינות מהאתר: {waiting}.", section="users"
        )
    admin_reports.forget("users")


def garmin_expired_text(user: User) -> str:
    """Where to reconnect depends on where the member is: the bot, the website, or either."""
    if user.telegram_chat_id is None:
        return "🔌 החיבור לגרמין פג תוקף. היכנס לאתר כדי להתחבר מחדש."
    if user.email:
        return "🔌 החיבור לגרמין פג תוקף. שלח /start כדי להתחבר מחדש, או התחבר מחדש באתר."
    return "🔌 החיבור לגרמין פג תוקף. שלח /start כדי להתחבר מחדש."


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def adopt_garmin_handoff_task(user_id: int) -> None:
    """
    The website just logged a member in to Garmin and left the token sealed
    for us (services/garmin_handoff.py). Store it properly, then start the
    same two syncs the bot starts after linking.
    """
    from app.services import garmin_handoff
    from app.services.admin_view import new_member_notice

    with Session(engine) as session:
        adopted = garmin_handoff.adopt(session, user_id)
        if adopted is None:
            return
        user = session.get(User, user_id)
        # A heads-up on every channel: if this wasn't the member, they find
        # out from the bot rather than from a stranger's runs on their page.
        notify(
            session, user, "🔗 חשבון Garmin חובר מהאתר. הנתונים שלך בדרך.",
            kind=notification_kinds.KIND_ACCOUNT,
            source_key=f"garmin_web_link:{datetime.now(timezone.utc).isoformat(timespec='minutes')}",
        )
        alert = new_member_notice(session, user) if adopted.first_link else None

    sync_one_user_task.delay(user_id)
    backfill_user_history_task.delay(user_id)

    if alert:
        admin_notice_task.delay(alert, "users")


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def backfill_notifications_task(user_id: int) -> None:
    """
    Queued by the Mini App (services/notifications.request_backfill), which
    cannot read chat_message itself. Idempotent, so a second run is harmless.
    """
    with Session(engine) as session:
        added = notifications.backfill_from_coach_events(session, user_id)
    if added:
        logger.info("Notifications backfill for user %s: %s added", user_id, added)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def poll_watch_uploads() -> None:
    """
    Every 30 minutes through the day: has anyone's watch uploaded something?

    Without this the post-workout message waited for the next scheduled
    sync - a 09:00 run answered at 20:00. Only users who want that message
    are checked, and each check is one small request; a full sync follows
    only when there really is something new.
    """
    if not settings.watch_poll_enabled or garmin_is_throttled():
        return

    with Session(engine) as session:
        user_ids = session.exec(
            select(User.id)
            .join(GarminAccount, GarminAccount.user_id == User.id)
            .where(
                GarminAccount.disconnected_at.is_(None),
                User.notify_post_workout.is_(True),
            )
        ).all()

    # Spread out, for the same single-IP reason as the scheduled sync.
    for index, user_id in enumerate(user_ids):
        check_watch_upload_task.apply_async(args=[user_id], countdown=index * 3)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def check_watch_upload_task(user_id: int) -> None:
    """
    One user's cheap check. It does not store the new upload time itself:
    the sync it triggers does, and the sync relies on seeing the old value
    first to tell "new data" from "nothing new".
    """
    if garmin_is_throttled():
        return

    with Session(engine) as session:
        account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
        if account is None or account.disconnected_at is not None:
            return
        stored = account.watch_last_upload_at
        token = account.encrypted_token

    try:
        latest = get_watch_last_upload(open_garmin(user_id, token))
    except GarminRateLimitError:
        mark_garmin_throttled()
        return
    except GarminAuthError:
        return  # the next scheduled sync handles a dead token and tells the user

    if latest is None:
        return
    if stored is not None and stored.tzinfo is None:
        stored = stored.replace(tzinfo=timezone.utc)
    if stored is None or latest > stored:
        sync_one_user_task.delay(user_id)


# --------------------------------------------------------------------------
# Workouts on the watch. On the default queue: each is two or three small
# Garmin requests, like a sync, and nothing here calls Claude.
# --------------------------------------------------------------------------

WORKOUT_REMOVE_KEYBOARD_TEXT = "🗑 הסרה מהשעון"


@contextmanager
def _workout_errors(chat_id: int, action: str):
    """Every way a Garmin workout action can fail, turned into one clear message."""
    try:
        yield
    except GarminRateLimitError:
        mark_garmin_throttled()
        send_telegram_message(chat_id, "⏳ גרמין מגבילים כרגע את הבקשות. נסה שוב בעוד כמה דקות.")
    except GarminAuthError:
        send_telegram_message(chat_id, "🔌 החיבור לגרמין פג תוקף. שלח /start כדי להתחבר מחדש.")
    except GarminRequestError as exc:
        # What was sent is in workout.sent_json; this line says why it failed.
        logger.error("Garmin rejected workout %s: %s", action, exc)
        send_telegram_message(
            chat_id, "⚠️ Garmin לא קיבלו את האימון. רשמתי את זה. אפשר לבקש מהמאמן גרסה פשוטה יותר."
        )
    except (workout_service.WorkoutNotFound, PermissionError):
        send_telegram_message(chat_id, "האימון הזה לא זמין לשליחה.")


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def send_workout_task(user_id: int, workout_id: int, day_iso: str) -> None:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None or user.telegram_chat_id is None:
            return
        with _workout_errors(user.telegram_chat_id, f"send {workout_id}"):
            row = workout_service.send_to_watch(
                session, user, workout_id, datetime.strptime(day_iso, "%Y-%m-%d").date()
            )
            send_telegram_message(
                user.telegram_chat_id,
                f"✅ *{row.name}* נכנס ללוח של Garmin ל-{row.scheduled_for.strftime('%d.%m')}.\n"
                "הוא יופיע בשעון אחרי הסנכרון הבא שלו.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(WORKOUT_REMOVE_KEYBOARD_TEXT, callback_data=f"wk:drop:{row.id}")
                ]]),
            )


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def workout_fit_task(user_id: int, workout_id: int) -> None:
    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None or user.telegram_chat_id is None:
            return
        with _workout_errors(user.telegram_chat_id, f"fit {workout_id}"):
            name, content = workout_service.fit_file(session, user, workout_id)
            send_telegram_document(user.telegram_chat_id, content, name, caption="📄 קובץ .fit")


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def remove_workout_task(user_id: int, workout_id: int, replaced: bool = False, tell: bool = True) -> None:
    """`replaced`: the old version of a workout that was just edited - said differently. `tell`: in Telegram."""
    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None:
            return
        if user.telegram_chat_id is None or not tell:
            # Edited on the website, or no Telegram at all: nobody to tell
            # there, but the old version must still come off the watch.
            try:
                workout_service.remove_from_watch(session, user, workout_id, via="web")
            except Exception:
                logger.exception("Removing workout %s for user %s failed", workout_id, user_id)
            return
        with _workout_errors(user.telegram_chat_id, f"remove {workout_id}"):
            workout_service.remove_from_watch(session, user, workout_id)
            send_telegram_message(
                user.telegram_chat_id,
                "🔁 הגרסה הקודמת הוסרה מהשעון." if replaced else "🗑 נמחק מהלו״ז ומהלוח של Garmin.",
            )


# --------------------------------------------------------------------------
# The website's coach chat. The website process only queues these: the
# answer needs the Anthropic key and the card buttons need Garmin, and
# neither is in the public process. Each returns what the chat shows; the
# website reads it back by task id (see routers/chat.py).
# --------------------------------------------------------------------------

# A whole week sent to Garmin one workout at a time, spaced out.
WEB_CARD_SOFT_LIMIT, WEB_CARD_HARD_LIMIT = 150, 180


# No time limits: this runs on threads (worker_chat), where Celery can't enforce
# them. The turn ends itself - TURN_SECONDS in core/claude_client.py.
@celery_app.task(bind=True)
def web_coach_turn_task(self, user_id: int, text: str) -> dict:
    from app.models.chat_message import CHANNEL_WEB
    from app.services import coach_turn, web_chat
    from app.services.live_answer import LiveAnswer

    # No id when it is called directly, as the tests do: nobody is watching.
    live = LiveAnswer(self.request.id) if self.request.id else None

    # Answered here only. The coach remembers one conversation across both
    # channels, but a question asked on the website doesn't buzz in Telegram.
    try:
        reply, tools_used = coach_turn.run_coach_turn(user_id, text, channel=CHANNEL_WEB, on_text=live)
    except Exception as exc:  # every failure becomes a line in the chat, never a dead spinner
        if not isinstance(exc, (coach_turn.CoachBusy, web_chat.QuotaExceeded)):
            logger.exception("Website coach turn failed for user %s", user_id)
        return {"ok": False, "message": web_chat.error_message(exc)}
    return {"ok": True, "reply": reply, "tools": sorted(tools_used)}


@celery_app.task(soft_time_limit=WEB_CARD_SOFT_LIMIT, time_limit=WEB_CARD_HARD_LIMIT)
def web_card_action_task(
    user_id: int, action: str, workout_id: int | None, day_iso: str | None, proposal_id: str | None
) -> dict:
    from app.services import web_chat

    with Session(engine) as session:
        try:
            message = web_chat.act_on_card(session, user_id, action, workout_id, day_iso, proposal_id)
        except web_chat.CardError as exc:
            return {"ok": False, "message": str(exc)}
        except Exception:
            logger.exception("Website card %s failed for user %s", action, user_id)
            return {"ok": False, "message": "משהו השתבש אצלי 😕 נסה שוב בעוד רגע."}
    return {"ok": True, "message": message}


@celery_app.task(soft_time_limit=WEB_CARD_SOFT_LIMIT, time_limit=WEB_CARD_HARD_LIMIT)
def web_account_task(user_id: int, action: str, note_id: int | None = None) -> dict:
    """The website's settings actions that touch tables the public process can't change."""
    from app.services import web_settings

    with Session(engine) as session:
        try:
            return web_settings.act(session, user_id, action, note_id)
        except Exception:
            logger.exception("Website account action %s failed for user %s", action, user_id)
            return {"ok": False, "message": "משהו השתבש אצלי 😕 נסה שוב בעוד רגע."}


@celery_app.task(soft_time_limit=WEB_CARD_SOFT_LIMIT, time_limit=WEB_CARD_HARD_LIMIT)
def member_usage_task(user_id: int) -> dict:
    """The quota ring in the coach chat: the public process can't read usage or limits."""
    from app.services.usage_limits import usage_in_tokens

    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None:
            return {"ok": False, "message": "המשתמש לא נמצא."}
        return {"ok": True, "usage": usage_in_tokens(session, user)}


@celery_app.task(soft_time_limit=WEB_CARD_SOFT_LIMIT, time_limit=WEB_CARD_HARD_LIMIT)
def health_day_task(user_id: int, offset: int) -> dict:
    """The health tab's day view: reads from Garmin whatever the cache lacks."""
    from app.services import health_day

    with Session(engine) as session:
        try:
            return {"ok": True, "day": health_day.load(session, user_id, offset)}
        except health_day.HealthDayError as exc:
            return {"ok": False, "message": str(exc)}
        except Exception:
            logger.exception("Health day %s failed for user %s", offset, user_id)
            return {"ok": False, "message": "משהו השתבש אצלי 😕 נסה שוב בעוד רגע."}


@celery_app.task(soft_time_limit=WEB_CARD_SOFT_LIMIT, time_limit=WEB_CARD_HARD_LIMIT)
def web_planner_task(user_id: int, action: str, params: dict | None = None) -> dict:
    """The website's schedule, calorie and manual-workout changes."""
    from app.services import web_planner

    with Session(engine) as session:
        try:
            return web_planner.act(session, user_id, action, params or {})
        except Exception:
            logger.exception("Website planner action %s failed for user %s", action, user_id)
            return {"ok": False, "message": "משהו השתבש אצלי 😕 נסה שוב בעוד רגע."}


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def prune_audit_log() -> None:
    """Nightly: the security log keeps RETENTION_DAYS (models/audit_event.py); hourly activity about a
    year; server samples and closed incidents per services/incidents.py; dead links and sessions per
    services/web_auth.prune."""
    from app.services import audit, web_auth

    with Session(engine) as session:
        removed = audit.prune(session)
    if removed:
        logger.info("Pruned %s old audit events", removed)
    with Session(engine) as session:
        dead = web_auth.prune(session)
    if dead:
        logger.info("Pruned %s dead links, sessions and unverified signups", dead)
    from app.services import activity

    from app.services import incidents

    with Session(engine) as session:
        activity.prune(session)
        incidents.prune(session)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def admin_report_task(admin_id: int, section: str, days: int) -> dict:
    """One screen of the owner's dashboard (services/admin_reports.py), kept a minute for the next look."""
    from app.services import admin_actions, admin_reports
    from app.services.sync_lock import _redis

    try:
        with Session(engine) as session:
            admin_actions.require_admin(session, admin_id)
            report = admin_reports.build(session, section, days, redis=_redis())
    except admin_actions.ActionError as err:
        return {"ok": False, "message": str(err)}
    except Exception:
        logger.exception("Admin report %s/%s failed", section, days)
        return {"ok": False, "message": "הדוח לא נטען. נסה שוב בעוד רגע."}
    admin_reports.keep(section, days, report)
    return {"ok": True, "report": report}


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def flush_activity_task() -> None:
    """Every 15 minutes: the hourly request counters from Redis into activity_hour."""
    from app.services import activity

    with Session(engine) as session:
        activity.flush(session)


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def health_check_task() -> None:
    """Every 15 minutes: the app's own health (services/health.py) and suspicious activity
    (services/incidents.py), as incidents on the owner's dashboard."""
    from app.services import admin_reports, health, incidents
    from app.services.sync_lock import _redis

    with Session(engine) as session:
        pushed = health.run(session, _redis())
        pushed += incidents.sync(session, "security", incidents.suspicious_activity(session))
        if pushed:
            admin_reports.forget("issues")


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def acknowledge_incident_task(admin_id: int, incident_id: int) -> dict:
    """The owner saw an incident on the dashboard: stop the reminders."""
    from app.services import admin_actions, admin_reports, incidents

    with Session(engine) as session:
        try:
            admin_actions.require_admin(session, admin_id)
        except admin_actions.ActionError as err:
            return {"ok": False, "message": str(err)}
        done = incidents.acknowledge(session, incident_id)
    admin_reports.forget("issues")
    return {"ok": done}


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def admin_notice_task(text: str, section: str = "overview") -> None:
    """A heads-up for the owner (a new member, say): to the admins' phones, never to Telegram."""
    from app.services import incidents

    with Session(engine) as session:
        incidents.push_admins(session, text, section=section)


# --- feedback (services/feedback.py) --------------------------------------------------


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def submit_feedback_task(user_id: int, category: str, text: str, context: Optional[str] = None) -> dict:
    """A member's feedback from the website: stored, then the owner's phone hears of it."""
    from app.services import admin_reports, feedback

    with Session(engine) as session:
        try:
            item = feedback.submit(session, user_id, "web", category, text, context)
        except feedback.FeedbackError as err:
            return {"ok": False, "message": str(err)}
        alert = feedback.notice(session, item)
    admin_reports.forget("feedback")
    admin_notice_task.delay(alert, "feedback")
    return {"ok": True}


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def feedback_status_task(admin_id: int, feedback_id: int, status: str) -> dict:
    from app.services import admin_actions, admin_reports, feedback

    with Session(engine) as session:
        try:
            admin_actions.require_admin(session, admin_id)
        except admin_actions.ActionError as err:
            return {"ok": False, "message": str(err)}
        done = feedback.set_status(session, feedback_id, status)
    admin_reports.forget("feedback")
    return {"ok": done}


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def feedback_reply_task(admin_id: int, feedback_id: int, text: str) -> dict:
    """The owner's answer: stored, then sent to the member wherever they are, as plain text."""
    from app.services import admin_actions, admin_reports, audit, delivery, feedback

    with Session(engine) as session:
        try:
            admin_actions.require_admin(session, admin_id)
            item = feedback.reply(session, feedback_id, text)
        except (admin_actions.ActionError, feedback.FeedbackError) as err:
            return {"ok": False, "message": str(err)}
        if item is None:
            return {"ok": False, "message": "המשוב לא נמצא. אולי המשתמש נמחק."}
        member = session.get(User, item.user_id)
        sent = True
        if member is not None:
            try:
                delivery.notify(
                    session, member, feedback.reply_text(item), kind=notification_kinds.KIND_FEEDBACK,
                    source_key=f"feedback-reply:{item.id}:{int(item.replied_at.timestamp())}",
                    link=None, markdown=False,
                )
            except Exception:
                logger.exception("Could not send the feedback reply %s", feedback_id)
                sent = False
        audit.record(session, audit.ADMIN_FEEDBACK_REPLY, user_id=item.user_id, detail={"by": admin_id, "feedback": item.id})
    admin_reports.forget("feedback")
    if not sent:
        return {"ok": False, "message": "התשובה נשמרה, אבל לא הגיעה למשתמש. נסה שוב."}
    return {"ok": True}


# --- the owner's actions from the dashboard (services/admin_actions.py) -------------


def _admin_action(fn, *args) -> dict:
    from app.services import admin_actions

    with Session(engine) as session:
        try:
            return {"ok": True, **(fn(session, *args) or {})}
        except admin_actions.ActionError as err:
            return {"ok": False, "message": str(err)}


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def admin_set_limit_task(admin_id: int, user_id: int, limit: Optional[float]) -> dict:
    from app.services import admin_actions, admin_reports

    result = _admin_action(lambda s: admin_actions.set_limit(s, admin_id, user_id, limit) and None)
    admin_reports.forget("users", "overview", f"member-{user_id}")
    return result


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def admin_delete_user_task(admin_id: int, user_id: int, confirm: str) -> dict:
    from app.services import admin_actions, admin_reports

    result = _admin_action(lambda s: {"name": admin_actions.delete_member(s, admin_id, user_id, confirm)})
    admin_reports.forget("users", "overview", "ai", "activity", "feedback", f"member-{user_id}")
    return result


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def admin_join_decision_task(admin_id: int, chat_id: int, approved: bool) -> dict:
    """A Telegram join request: the decision, then the requester hears it in the bot."""
    from app.services import admin_actions, admin_reports

    decided = []
    result = _admin_action(lambda s: decided.append(admin_actions.decide_join(s, admin_id, chat_id, approved)))
    admin_reports.forget("users", "overview")
    if decided:
        try:
            send_telegram_message(
                chat_id,
                "🎉 *הבקשה שלך אושרה!*\n\nשלח /start כדי להתחיל." if approved else "הבקשה שלך להצטרפות לא אושרה.",
            )
        except Exception:
            # Blocked the bot, or deleted the chat. The decision stands.
            logger.warning("Could not tell chat %s of the decision", chat_id, exc_info=True)
    return result


@celery_app.task(soft_time_limit=SMALL_SOFT_LIMIT, time_limit=SMALL_HARD_LIMIT)
def admin_signup_decision_task(admin_id: int, signup_id: int, approved: bool) -> dict:
    """A website signup: the decision, then the email that says so."""
    from app.services import admin_actions, admin_reports, web_emails

    decided = []

    def decide(session):
        # Read while the session is open: the row is detached once it closes.
        signup = admin_actions.decide_web(session, admin_id, signup_id, approved).signup
        decided.append((signup.email, signup.display_name))

    result = _admin_action(decide)
    admin_reports.forget("users", "overview")
    if decided:
        message = (web_emails.signup_approved if approved else web_emails.signup_rejected)(*decided[0])
        send_email_task.delay(message.to, message.subject, message.body)
    return result
