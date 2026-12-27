"""
The training week, Sunday to Saturday: what was actually done (every
workout that synced or was added by hand), what is planned (saved in the
bot or on the watch), and the old weekly template where one is still active.

Shared by the "🗓 לו״ז אימונים שבועי" screen and the coach's
get_training_schedule tool, so the athlete and the coach always look at the
same week.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlmodel import Session, col, select

from app.core import clock
from app.models.activity import Activity
from app.models.plan_session import DAY_NAMES_HE, PlanSession, week_index
from app.models.workout import STATUS_SENT, StoredWorkout
from app.models.workout_result import WorkoutResult
from app.services import workout_log
from app.services.plan_view import active_plans, discipline_label
from app.services.workout_changes import difference, origin_of, recent_changes, size_of
from app.services.workout_match import activity_family
from app.services.workouts import scheduled_between

PLANNED, DONE, MISSED = "planned", "done", "missed"


def week_start(day: date) -> date:
    """The Sunday that starts `day`'s week."""
    return day - timedelta(days=week_index(day))


@dataclass
class DayPlan:
    day: date
    done: list[Activity] = field(default_factory=list)
    planned: list[tuple[StoredWorkout, str]] = field(default_factory=list)  # (workout, planned/done/missed)
    template: list[tuple[PlanSession, str]] = field(default_factory=list)  # (session, discipline)
    # The workout log's answer, by planned workout: what fulfilled it, on any
    # day. None while the log is closed for this athlete.
    fulfilled: dict[int, Activity] | None = None

    def fulfilled_by(self, workout: StoredWorkout, unmatched: list[Activity]) -> Activity | None:
        """The activity to show for a done workout, taken off `unmatched` when it is this day's."""
        if self.fulfilled is not None:
            match = self.fulfilled.get(workout.id)
        else:
            match = next((a for a in unmatched if activity_family(a.activity_type) == workout.sport), None)
        if match in unmatched:
            unmatched.remove(match)
        return match


def _fulfilled(session: Session, user_id: int, planned: list[StoredWorkout]) -> dict[int, Activity] | None:
    if not workout_log.checks_open_for(session, user_id):
        return None
    rows = session.exec(
        select(WorkoutResult.workout_id, Activity)
        .join(Activity, col(Activity.id) == col(WorkoutResult.activity_id))
        .where(WorkoutResult.user_id == user_id, col(WorkoutResult.workout_id).in_([w.id for w in planned]))
    ).all()
    return dict(rows)


def week_schedule(session: Session, user_id: int, week_offset: int = 0) -> list[DayPlan]:
    today = clock.today()
    first = week_start(today) + timedelta(weeks=week_offset)
    last = first + timedelta(days=6)
    days = {first + timedelta(days=i): DayPlan(first + timedelta(days=i)) for i in range(7)}

    activities = session.exec(
        select(Activity)
        .where(
            Activity.user_id == user_id,
            Activity.start_time >= datetime.combine(first, datetime.min.time()),
            Activity.start_time < datetime.combine(last + timedelta(days=1), datetime.min.time()),
        )
        .order_by(col(Activity.start_time))
    ).all()
    for activity in activities:
        days[activity.start_time.date()].done.append(activity)

    planned = scheduled_between(session, user_id, first, last)
    fulfilled = _fulfilled(session, user_id, planned)
    # Workouts from before the log, or not evaluated yet: for them the old
    # rule still answers - the same sport on the same day.
    logged = workout_log.results_for(session, user_id, [a.id for a in activities]) if fulfilled is not None else {}
    unlogged = [a for a in activities if a.id not in logged]
    for workout in planned:
        day = days[workout.scheduled_for]
        day.fulfilled = fulfilled
        if fulfilled is not None:
            if workout.id not in fulfilled:
                same = next((a for a in unlogged if a in day.done and activity_family(a.activity_type) == workout.sport), None)
                if same is not None:
                    unlogged.remove(same)
                    fulfilled[workout.id] = same
            # Until the week is over there is still time to do it.
            state = DONE if workout.id in fulfilled else MISSED if last < today else PLANNED
            day.planned.append((workout, state))
            continue
        families_done = {activity_family(a.activity_type) for a in day.done}
        if workout.sport in families_done:
            state = DONE
        elif workout.scheduled_for < today:
            state = MISSED
        else:
            state = PLANNED
        day.planned.append((workout, state))

    plans = {p.id: p.discipline for p in active_plans(session, user_id)}
    if plans:
        for item in session.exec(select(PlanSession).where(col(PlanSession.plan_id).in_(list(plans)))).all():
            for day in days.values():
                if week_index(day.day) == item.day_of_week:
                    day.template.append((item, plans[item.plan_id]))

    return [days[first + timedelta(days=i)] for i in range(7)]


def schedule_as_dict(session: Session, user_id: int, week_offset: int = 0) -> dict:
    """The same week, for the coach."""
    week = week_schedule(session, user_id, week_offset)
    detailed = workout_log.checks_open_for(session, user_id)
    results = workout_log.results_for(session, user_id, [a.id for d in week for a in d.done]) if detailed else {}

    def log(activity: Activity) -> dict:
        """Planned and performed side by side; "extra" is a workout that wasn't in the plan."""
        if not detailed:
            return {}
        if activity.id not in results:
            return {"activity_id": activity.id}  # not evaluated: neither matched nor an extra
        told = workout_log.comparison(results[activity.id])
        return {"activity_id": activity.id, "against_plan": told or "extra"}

    def plan(workout: StoredWorkout) -> dict:
        return {"proposed_size": size_of(workout.spec), **origin_of(session, workout)} if detailed else {}

    changes = {"changes_last_14_days": [
        {
            "workout_id": c.workout_id, "name": c.before["name"], "what": c.kind, "by": c.actor,
            "on": clock.utc_to_local_date(c.at).isoformat(), "replaced_by": c.replaced_by, "reason": c.reason,
            "changed": difference(c.before, c.after) if c.kind in ("edited", "moved") else [],
        }
        for c in recent_changes(session, user_id, clock.now_utc() - timedelta(days=14))
    ]} if detailed else {}
    return {
        **changes,
        "week_starts": week[0].day.isoformat(),
        "days": [
            {
                "date": d.day.isoformat(),
                "day": DAY_NAMES_HE[week_index(d.day)],
                "done": [
                    {
                        "type": a.activity_type,
                        "name": a.activity_name,
                        "minutes": round((a.duration_seconds or 0) / 60),
                        "km": round((a.distance_meters or 0) / 1000, 2) or None,
                        **log(a),
                    }
                    for a in d.done
                ],
                "planned": [
                    {
                        "workout_id": w.id,
                        "sport": w.sport,
                        "name": w.name,
                        "on_watch": w.status == STATUS_SENT,
                        "state": state,
                        **plan(w),
                    }
                    for w, state in d.planned
                ],
                "weekly_template": [
                    {"discipline": discipline_label(disc), "title": s.title, "is_rest": s.is_rest}
                    for s, disc in d.template
                ],
            }
            for d in week
        ],
    }
