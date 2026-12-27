"""
The history of planned workouts: writing it, and the two questions it
answers - which version was in force at a given moment, and whether a
workout is still what the coach proposed.
"""

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session, col, select

from app.models.workout import STATUS_PLANNED, STATUS_SENT, StoredWorkout
from app.models.workout_change import APPROVED, BY_COACH, BY_USER, CREATED, DELETED, EDITED, MOVED, REPLACED, VIA_BOT, WorkoutChange
from app.services.workout_schema import ExerciseBlock, Repeat, estimated_seconds, parse_workout

APPROVED_STATUSES = (STATUS_PLANNED, STATUS_SENT)

AS_PROPOSED = "as_proposed"
CHANGED_BY_ATHLETE = "changed_by_athlete"
CHANGED_WITH_COACH = "changed_with_coach"


def snapshot(row: StoredWorkout) -> dict:
    return {
        "status": row.status,
        "date": row.scheduled_for.isoformat() if row.scheduled_for else None,
        "name": row.name,
        "spec": row.spec,
        "garmin_workout_id": row.garmin_workout_id,
    }


def record(
    session: Session, row: StoredWorkout, kind: str, before: Optional[dict], *,
    actor: str = BY_USER, via: str = VIA_BOT, reason: Optional[str] = None,
    after: Optional[dict] = None, replaced_by: Optional[int] = None,
) -> None:
    """Adds one entry without committing, so the change and its history are saved together."""
    session.add(WorkoutChange(
        user_id=row.user_id, workout_id=row.id, kind=kind, actor=actor, via=via,
        before=before, after=after or snapshot(row), reason=reason, replaced_by=replaced_by,
    ))


def changes_of(session: Session, workout_ids: list[int]) -> dict[int, list[WorkoutChange]]:
    """Oldest first, by workout."""
    result: dict[int, list[WorkoutChange]] = {i: [] for i in workout_ids}
    if workout_ids:
        for change in session.exec(
            select(WorkoutChange).where(col(WorkoutChange.workout_id).in_(workout_ids))
            .order_by(col(WorkoutChange.at), col(WorkoutChange.id))
        ).all():
            result[change.workout_id].append(change)
    return result


def _utc(stamp: datetime) -> datetime:
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def version_at(row: StoredWorkout, changes: list[WorkoutChange], moment: datetime) -> Optional[dict]:
    """
    The approved version in force at `moment` (UTC), or None if the workout
    was not approved then. Before the first recorded change the workout was
    whatever that change found; one with no history at all predates the log,
    and its row is the best there is.
    """
    moment = _utc(moment)
    if _utc(row.created_at) > moment:
        return None
    state = changes[0].before if changes else snapshot(row)
    for change in changes:
        if _utc(change.at) <= moment:
            state = change.after
    return state if state and state["status"] in APPROVED_STATUSES else None


def garmin_ids(row: StoredWorkout, changes: list[WorkoutChange]) -> set[int]:
    """Every id this workout ever had in Garmin: an edit uploads a new copy, and the watch may still hold the old one."""
    found = {row.garmin_workout_id}
    for change in changes:
        found |= {(change.before or {}).get("garmin_workout_id"), (change.after or {}).get("garmin_workout_id")}
    return found - {None}


def size_of(spec: dict) -> dict:
    """How big a planned workout is, in the numbers a person would quote."""
    workout, _ = parse_workout(spec)
    if workout is None:
        return {}
    meters = sets = 0
    for item in workout.steps:
        if isinstance(item, ExerciseBlock):
            sets += item.sets
        elif isinstance(item, Repeat):
            meters += item.times * sum(s.meters or 0 for s in item.steps)
        else:
            meters += item.meters or 0
    size = {"minutes": round(estimated_seconds(workout) / 60)}
    if meters:
        size["km"] = round(meters / 1000, 2)
    if sets:
        size["sets"] = sets
    return size


def difference(old: dict, new: dict) -> list[dict]:
    """What a person would say changed between two snapshots. Empty when nothing did."""
    result = [
        {"what": what, "from": a, "to": b}
        for what, a, b in (("date", old["date"], new["date"]), ("name", old["name"], new["name"]))
        if a != b and a is not None
    ]
    if old["spec"].get("steps") != new["spec"].get("steps"):
        a, b = size_of(old["spec"]), size_of(new["spec"])
        sizes = [{"what": k, "from": a.get(k), "to": b.get(k)} for k in ("km", "sets", "minutes") if a.get(k) != b.get(k)]
        result += sizes or [{"what": "content"}]
    return result


def origin_of(session: Session, row: StoredWorkout) -> dict:
    """
    Whether an approved workout is still what the coach proposed. Decided by
    comparing versions, never guessed: {"origin": [labels], "changed": [...]}.
    """
    history: list[WorkoutChange] = []
    current, seen, with_coach = row.id, set(), False
    while current is not None and current not in seen:
        seen.add(current)
        history = changes_of(session, [current])[current] + history
        # The version this one replaced, if any.
        current = session.exec(
            select(WorkoutChange.workout_id).where(
                WorkoutChange.replaced_by == current,
                WorkoutChange.user_id == row.user_id, WorkoutChange.kind == REPLACED,
            )
        ).first()
        with_coach = with_coach or current is not None

    # An accepted Saturday proposal changes the workout itself.
    with_coach = with_coach or any(c.kind in (EDITED, MOVED) and c.actor == BY_COACH for c in history)
    proposal = next((c.after for c in history if c.kind == CREATED), None)
    changed = difference(proposal, snapshot(row)) if proposal else []
    by_athlete = any(
        c.kind in (EDITED, MOVED)
        # Approved for a day other than the one proposed.
        or (c.kind == APPROVED and c.before and c.before["date"] and c.before["date"] != c.after["date"])
        for c in history if c.actor == BY_USER
    )
    labels = [label for label, on in ((CHANGED_BY_ATHLETE, by_athlete), (CHANGED_WITH_COACH, with_coach)) if on]
    if proposal and not changed:
        labels = []  # changed and changed back
    return {"origin": labels or [AS_PROPOSED], "changed": changed}


def recent_changes(session: Session, user_id: int, since: datetime) -> list[WorkoutChange]:
    """Changes to workouts the athlete approved; what happens to a proposal is not news."""
    rows = session.exec(
        select(WorkoutChange).where(
            WorkoutChange.user_id == user_id, WorkoutChange.at >= since,
            col(WorkoutChange.kind).in_((MOVED, EDITED, REPLACED, DELETED)),
        ).order_by(col(WorkoutChange.at), col(WorkoutChange.id))
    ).all()
    return [c for c in rows if (c.before or {}).get("status") in APPROVED_STATUSES]

