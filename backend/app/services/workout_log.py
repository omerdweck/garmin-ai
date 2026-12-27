"""
The workout log: every performed workout, the approved plan it fulfilled (if
any), and whether that plan's conditions were kept.

What was done is the truth. It lives in `activity`, and every total - load,
volume, progress - is computed from there. The plan is kept beside it only
to compare and explain, so "planned 5, ran 6" is always both numbers and
never a contradiction.

workout_match decides which plan, workout_check decides how it went; this
module reads and writes the database for them.
"""

import logging
from datetime import datetime, time, timedelta, timezone
from typing import Optional

from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from app.core import clock
from app.core.config import settings
from app.models.activity import SOURCE_MANUAL, Activity
from app.models.user import User
from app.models.workout import StoredWorkout
from app.models.workout_result import WorkoutResult
from app.services import workout_check
from app.services.workout_changes import APPROVED_STATUSES, changes_of, garmin_ids, size_of, snapshot, version_at
from app.services.workout_match import (
    CORRECTED, EXTRA, Candidate, Performed, activity_family, best, score,
)
from app.services.workout_schema import parse_workout

logger = logging.getLogger(__name__)

# How far around a workout's day to look for its plan. Wider than any match,
# as the plan may have been moved since.
NEARBY = timedelta(days=10)
# A result missed at sync time (a crash, a release in between) is made up for
# this long afterwards.
CATCH_UP = timedelta(days=14)

LOCK_NAMESPACE = 7_261  # any number no other advisory lock here uses


def checks_open(telegram_chat_id: Optional[int]) -> bool:
    """Who sees the results. See WORKOUT_CHECKS_OPEN in config.py."""
    if settings.workout_checks_open:
        return True
    return settings.admin_chat_id is not None and telegram_chat_id == settings.admin_chat_id


def checks_open_for(session: Session, user_id: int) -> bool:
    """The same, where only the id is known. One column: the website's role may not read the whole row."""
    return checks_open(session.exec(select(User.telegram_chat_id).where(User.id == user_id)).first())


def _started_at(activity: Activity) -> datetime:
    """The moment that decides which version was in force, in UTC."""
    start = activity.start_time
    if activity.source == SOURCE_MANUAL:
        # Entered afterwards, with no real start time: anything approved by
        # the end of that day counts.
        start = datetime.combine(start.date(), time.max)
    return start.replace(tzinfo=clock.LOCAL_TZ).astimezone(timezone.utc)


def _performed(activity: Activity) -> Performed:
    workout_id = (activity.raw_json or {}).get("workoutId")
    return Performed(
        sport=activity_family(activity.activity_type), day=activity.start_time.date(),
        meters=activity.distance_meters, seconds=activity.duration_seconds,
        garmin_workout_id=workout_id if isinstance(workout_id, int) else None,
    )


def _measured(activity: Activity) -> workout_check.Performed:
    raw, detail = activity.raw_json or {}, activity.detail or {}
    return workout_check.Performed(
        meters=activity.distance_meters, seconds=activity.duration_seconds, avg_hr=activity.avg_heart_rate,
        avg_power=raw.get("avgPower"),
        avg_cadence=raw.get("averageRunningCadenceInStepsPerMinute") or raw.get("averageBikingCadenceInRevPerMinute"),
        laps=detail.get("laps"), zones=detail.get("zones"),
        sets=(activity.exercise_sets or {}).get("exerciseSets"),
        manual=activity.source == SOURCE_MANUAL,
    )


def _candidates(session: Session, activity: Activity) -> dict[int, tuple[Candidate, dict]]:
    """Workouts approved before this one started, as they stood then."""
    done, moment = _performed(activity), _started_at(activity)
    rows = session.exec(
        select(StoredWorkout).where(
            StoredWorkout.user_id == activity.user_id,
            or_(
                col(StoredWorkout.scheduled_for).between(done.day - NEARBY, done.day + NEARBY),
                StoredWorkout.garmin_workout_id == done.garmin_workout_id if done.garmin_workout_id else False,
            ),
        )
    ).all()
    history = changes_of(session, [r.id for r in rows])
    found = {}
    for row in rows:
        version = version_at(row, history[row.id], moment)
        workout = parse_workout(version["spec"])[0] if version else None
        if workout is None:
            continue
        size = size_of(version["spec"])
        found[row.id] = Candidate(
            workout_id=row.id, sport=row.sport,
            day=datetime.fromisoformat(version["date"]).date() if version["date"] else None,
            meters=size["km"] * 1000 if "km" in size else None, seconds=size["minutes"] * 60,
            garmin_ids=frozenset(garmin_ids(row, history[row.id])),
        ), version
    return found


def _lock(session: Session, user_id: int) -> None:
    """One evaluation per athlete at a time: the sync, the detail fetch and the message can overlap."""
    session.execute(select(func.pg_advisory_xact_lock(LOCK_NAMESPACE, user_id)))


def _result_of(session: Session, activity_id: int) -> Optional[WorkoutResult]:
    return session.exec(select(WorkoutResult).where(WorkoutResult.activity_id == activity_id)).first()


def _holders(session: Session, activity: Activity, workout_ids: list[int]) -> dict[int, WorkoutResult]:
    if not workout_ids:
        return {}
    rows = session.exec(
        select(WorkoutResult).where(
            WorkoutResult.user_id == activity.user_id, WorkoutResult.activity_id != activity.id,
            col(WorkoutResult.workout_id).in_(workout_ids),
        )
    ).all()
    return {r.workout_id: r for r in rows}


def _write(
    session: Session, activity: Activity, workout_id: Optional[int], method: str, planned: Optional[dict]
) -> WorkoutResult:
    from app.services.workouts import user_ftp

    workout = parse_workout(planned["spec"])[0] if planned else None
    checked = workout_check.check(workout, _measured(activity), user_ftp(session, activity.user_id)) if workout else None
    result = _result_of(session, activity.id) or WorkoutResult(
        user_id=activity.user_id, activity_id=activity.id, method=method, rules_version=workout_check.RULES_VERSION,
    )
    result.workout_id, result.method, result.planned = workout_id, method, planned
    result.verdict = checked["verdict"] if checked else None
    result.checks = checked
    result.rules_version, result.updated_at = workout_check.RULES_VERSION, clock.now_utc()
    session.add(result)
    session.flush()
    return result


def _evaluate(session: Session, activity: Activity) -> WorkoutResult:
    current = _result_of(session, activity.id)
    if current is not None and current.method == CORRECTED:
        return _write(session, activity, current.workout_id, CORRECTED, current.planned)

    done, candidates = _performed(activity), _candidates(session, activity)
    holders = _holders(session, activity, list(candidates))
    available = []
    for workout_id, (candidate, _) in candidates.items():
        holder = holders.get(workout_id)
        if holder is not None:
            theirs = score(_performed(session.get(Activity, holder.activity_id)), candidate)
            mine = score(done, candidate)
            # Taken - unless this workout explains the plan better: Monday's
            # run stood in for Wednesday's until Wednesday's was run.
            if holder.method == CORRECTED or mine is None or (theirs is not None and theirs <= mine):
                continue
        available.append(candidate)

    plan, method = best(done, available)
    if plan is None:
        return _write(session, activity, None, EXTRA, None)
    displaced = _release(session, holders.get(plan.workout_id))
    result = _write(session, activity, plan.workout_id, method, candidates[plan.workout_id][1])
    if displaced is not None:
        _evaluate(session, displaced)
    return result


def _release(session: Session, holder: Optional[WorkoutResult]) -> Optional[Activity]:
    """Frees a planned workout. Returns the workout that held it, to be matched again."""
    if holder is None:
        return None
    holder.workout_id = None
    holder.method = EXTRA
    session.add(holder)
    session.flush()
    return session.get(Activity, holder.activity_id)


def evaluate(session: Session, activity: Activity) -> WorkoutResult:
    """
    Matches and checks one performed workout and stores the result. Safe to
    repeat: again when the laps arrive, again before the message is written.
    """
    _lock(session, activity.user_id)
    result = _evaluate(session, activity)
    session.commit()
    session.refresh(result)
    return result


def evaluate_safely(session: Session, activity: Activity) -> Optional[WorkoutResult]:
    """For callers whose own work already succeeded and must not fail because of the log."""
    activity_id = activity.id
    try:
        return evaluate(session, activity)
    except Exception:
        session.rollback()
        logger.exception("Evaluating activity %s failed", activity_id)
        return None


def evaluate_pending(session: Session, user_id: int) -> None:
    """
    Every recent workout without a result yet, oldest first - and the extras
    again: the plan one of them fits may have been freed since, when another
    workout was deleted or corrected. Never raises: a sync that succeeded must
    not fail because of the log.
    """
    try:
        rows = _pending(session, user_id)
    except Exception:
        session.rollback()
        logger.exception("Finding workouts to evaluate for user %s failed", user_id)
        return
    for activity in rows:
        evaluate_safely(session, activity)


def _pending(session: Session, user_id: int) -> list[Activity]:
    return session.exec(
        select(Activity)
        .outerjoin(WorkoutResult, col(WorkoutResult.activity_id) == col(Activity.id))
        .where(
            Activity.user_id == user_id, Activity.start_time >= clock.now_local_naive() - CATCH_UP,
            or_(col(WorkoutResult.id).is_(None), WorkoutResult.method == EXTRA),
        )
        .order_by(col(Activity.start_time))
    ).all()


def set_match(session: Session, user_id: int, activity_id: int, workout_id: Optional[int]) -> Optional[WorkoutResult]:
    """
    The athlete says which planned workout this was, or that it was none
    (`workout_id=None`). Final: no later sync changes it. None if either is
    not theirs, or the workout was never approved.
    """
    activity = session.get(Activity, activity_id)
    if activity is None or activity.user_id != user_id:
        return None
    _lock(session, user_id)
    planned = displaced = None
    if workout_id is not None:
        row = session.get(StoredWorkout, workout_id)
        if row is None or row.user_id != user_id:
            session.rollback()
            return None
        planned = version_at(row, changes_of(session, [row.id])[row.id], _started_at(activity))
        if planned is None and row.status in APPROVED_STATUSES:
            planned = snapshot(row)
        if planned is None:
            session.rollback()
            return None
        displaced = _release(session, _holders(session, activity, [workout_id]).get(workout_id))
    result = _write(session, activity, workout_id, CORRECTED, planned)
    if displaced is not None:
        _evaluate(session, displaced)
    session.commit()
    session.refresh(result)
    return result


# --- reading ---------------------------------------------------------------------------

def results_for(session: Session, user_id: int, activity_ids: list[int]) -> dict[int, WorkoutResult]:
    if not activity_ids:
        return {}
    rows = session.exec(
        select(WorkoutResult).where(
            WorkoutResult.user_id == user_id, col(WorkoutResult.activity_id).in_(activity_ids)
        )
    ).all()
    return {r.activity_id: r for r in rows}


def still_to_do(session: Session, user_id: int, rows: list) -> list:
    """
    Planned workouts (anything with an `id`) without the ones already done,
    perhaps a day early. All of them where the log is closed.
    """
    if not rows or not checks_open_for(session, user_id):
        return list(rows)
    done = set(session.exec(
        select(WorkoutResult.workout_id).where(
            WorkoutResult.user_id == user_id, col(WorkoutResult.workout_id).in_([r.id for r in rows])
        )
    ).all())
    return [r for r in rows if r.id not in done]


def performed_as_dict(activity: Activity) -> dict:
    done = {
        "activity_id": activity.id,
        "date": activity.start_time.date().isoformat(),
        "type": activity.activity_type,
        "name": activity.activity_name,
        "minutes": round((activity.duration_seconds or 0) / 60),
        "km": round((activity.distance_meters or 0) / 1000, 2) or None,
        "avg_heart_rate": activity.avg_heart_rate,
        "entered_by_hand": activity.source == SOURCE_MANUAL or None,
    }
    return {k: v for k, v in done.items() if v is not None}


def comparison(result: Optional[WorkoutResult]) -> Optional[dict]:
    """The planned side and the verdict, for the coach. None for a workout that had no plan."""
    if result is None or not result.planned:
        return None
    checks = result.checks or {}
    return {
        "workout_id": result.workout_id,
        "matched_by": result.method,
        "proposed": {"name": result.planned["name"], "date": result.planned["date"], **size_of(result.planned["spec"])},
        "verdict": result.verdict,
        "checks": checks.get("checks", []),
        "steps": checks.get("segments", []),
        "notes": checks.get("notes", []),
    }


def next_approved(session: Session, user_id: int, after: datetime) -> Optional[StoredWorkout]:
    """
    The next workout on the calendar that wasn't done yet. Later the same day
    counts: a morning run may be followed by an evening gym session.
    """
    done = select(WorkoutResult.workout_id).where(
        WorkoutResult.user_id == user_id, col(WorkoutResult.workout_id).is_not(None)
    )
    return session.exec(
        select(StoredWorkout).where(
            StoredWorkout.user_id == user_id, col(StoredWorkout.status).in_(APPROVED_STATUSES),
            StoredWorkout.scheduled_for >= max(after.date(), clock.today()), col(StoredWorkout.id).not_in(done),
        ).order_by(col(StoredWorkout.scheduled_for), col(StoredWorkout.id))
    ).first()
