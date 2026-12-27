"""
The Celery application instance - the object that turns a decorated
Python function into a background task, and knows how to talk to Redis
(the broker) to hand work off to / receive it from workers.

Three separate processes point at this same module:
- the FastAPI app, when it enqueues a task with `.delay(...)`
- the `worker` service (docker-compose), started as
  `celery -A app.celery_app worker` - actually executes tasks
- the `beat` service, started as `celery -A app.celery_app beat` - the
  scheduler that enqueues tasks on a timer, but never executes them itself
"""

from celery import Celery
from celery.schedules import crontab

from app.core import clock
from app.core.config import settings

redis_url = settings.redis_url

celery_app = Celery(
    "garmin_ai",
    broker=redis_url,
    backend=redis_url,
    # Registers @celery_app.task-decorated functions in app/tasks.py -
    # Celery imports this module itself once the app starts, instead of
    # us importing app.tasks directly here (which would be circular:
    # app/tasks.py needs `celery_app` to already exist to decorate with it).
    include=["app.tasks"],
)

# Beat schedule times are in UTC by default - set explicitly so "06:00"
# means 06:00 Israel time, not UTC.
# One task at a time per worker process, taken only when it is free. The
# default (4) lets a process reserve tasks while busy with a slow one, so a
# user's sync waits behind someone else's backfill while another process
# sits idle.
celery_app.conf.worker_prefetch_multiplier = 1

# The default is a day, and a health day's answer is ~20 KB. The page waits
# five minutes at most for any job (frontend/src/api.ts).
celery_app.conf.result_expires = 60 * 60

# Three queues, three workers. Summaries and the coach's own messages, which
# wait on Claude (10-30s a call), go to "coach"; syncs and dispatchers stay on
# the default queue. Without the split, a burst of summaries occupies every
# worker process and the syncs - including the one a user just asked for with 🔄 - wait behind it.
COACH_QUEUE = "coach"
# A question asked on the website: somebody is looking at the screen. Apart from
# the summaries, or whoever writes at five past the summary hour waits for all
# of them. Its worker (worker_chat) runs on threads: a turn is nearly all waiting.
CHAT_QUEUE = "chat"
celery_app.conf.task_default_queue = "celery"
celery_app.conf.task_routes = {
    "app.tasks.send_daily_summary_task": {"queue": COACH_QUEUE},
    "app.tasks.send_weekly_summary_task": {"queue": COACH_QUEUE},
    "app.tasks.saturday_review_task": {"queue": COACH_QUEUE},
    "app.tasks.deliver_coach_event_task": {"queue": COACH_QUEUE},
    "app.tasks.web_coach_turn_task": {"queue": CHAT_QUEUE},
}

celery_app.conf.timezone = clock.LOCAL_TZ.key  # "Asia/Jerusalem" - one definition, in clock.py

celery_app.conf.beat_schedule = {
    # The one-time import of each user's past year. Every 10 minutes, but
    # the task returns at once outside 23:00-06:00 - see dispatch_history_import.
    "history-import": {
        "task": "app.tasks.dispatch_history_import",
        "schedule": crontab(minute="*/10"),
    },
    # Twice a day: 08:00 catches the previous night's finalized sleep/HRV
    # data, 20:00 catches the day's steps/activities/stress before bed.
    "sync-all-garmin-accounts-morning": {
        "task": "app.tasks.sync_all_linked_accounts",
        "schedule": crontab(hour=8, minute=0),
    },
    "sync-all-garmin-accounts-evening": {
        "task": "app.tasks.sync_all_linked_accounts",
        "schedule": crontab(hour=20, minute=0),
    },
    # Wakes up every hour and dispatches summaries to whoever chose that
    # hour - one static schedule entry regardless of how many different
    # times users pick. Runs at :05 so it lands just after the 20:00 sync
    # rather than racing it, giving the evening summary fresh data.
    # Hourly at :15 - offset from the summaries at :05 so the two fan-outs
    # never overlap, and away from the :00 syncs.
    "dispatch-calorie-reminders": {
        "task": "app.tasks.dispatch_calorie_reminders",
        "schedule": crontab(minute=15),
    },
    # Hourly at :25 - after the calorie reminders at :15 and the summaries
    # at :05, so no two fan-outs land together.
    "dispatch-weekly-summaries": {
        "task": "app.tasks.dispatch_weekly_summaries",
        "schedule": crontab(minute=25),
    },
    # Every 30 minutes from 06:10 to 21:40: a cheap "has the watch uploaded?"
    # per opted-in user, so the post-workout message follows the workout
    # rather than the next twice-daily sync. Minutes 10/40 stay clear of the
    # :00 syncs and the :05/:15/:25 dispatchers.
    "poll-watch-uploads": {
        "task": "app.tasks.poll_watch_uploads",
        "schedule": crontab(minute="10,40", hour="6-21"),
    },
    # Every 15 minutes at 2/17/32/47, clear of the :00 syncs and the
    # :05/:15/:25 dispatchers: the app's health, to the owner. Its heartbeat
    # is what the server's own check (scripts/healthcheck.sh) watches.
    "health-check": {
        "task": "app.tasks.health_check_task",
        "schedule": crontab(minute="2,17,32,47"),
    },
    # 03:45, after the nightly backup at 03:30: the security log keeps 180 days.
    "prune-audit-log": {
        "task": "app.tasks.prune_audit_log",
        "schedule": crontab(hour=3, minute=45),
    },
    # The admin dashboard's activity counters, Redis -> activity_hour.
    "flush-activity": {
        "task": "app.tasks.flush_activity_task",
        "schedule": crontab(minute="4,19,34,49"),
    },
    "dispatch-daily-summaries": {
        "task": "app.tasks.dispatch_daily_summaries",
        "schedule": crontab(minute=5),
    },
}
