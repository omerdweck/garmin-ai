"""
Programs toward a goal: checking what the coach drew up, approving it once,
and putting each regular week on the calendar.

The coach decides the content. The limits are here, in code: how fast volume
may grow, that week one starts from what the athlete really does, and that the
weeks end on the goal's date.
"""

from datetime import date, timedelta
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core import clock
from app.models.plan_session import week_index
from app.models.training_program import ACTIVE, ENDED, PROPOSED, REJECTED, TrainingProgram
from app.models.user import User
from app.models.workout import STATUS_PLANNED, StoredWorkout
from app.services import workout_stats, workouts
from app.services.program_week import KEY, dated_week, minutes_of
from app.services.workout_schema import Sport, Workout, parse_workout, resolve_exercise

MIN_WEEKS, MAX_WEEKS = 4, 52
MAX_GROWTH = 1.10
# Coming back from an easy week is a return, not growth.
GROWTH_LOOKBACK_WEEKS = 3
MAX_WEEKS_BETWEEN_CHECKPOINTS = 6
# Someone who hardly trains may still start with two short hours a week.
LOWEST_START_CAP_MINUTES = 120
STARTING_WEEKS = 4


class ProgramError(ValueError):
    """What is wrong, for the coach to fix."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Goal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["time_over_distance", "distance", "strength", "consistency"]
    title: str = Field(min_length=3, max_length=120)
    sport: Sport
    target_date: date
    distance_m: Optional[int] = Field(default=None, ge=100, le=1_000_000)
    target_seconds: Optional[int] = Field(default=None, ge=30, le=60 * 60 * 60)
    exercise: Optional[str] = None
    weight_kg: Optional[float] = Field(default=None, gt=0, le=500)
    reps: Optional[int] = Field(default=None, ge=1, le=100)
    workouts_per_week: Optional[int] = Field(default=None, ge=1, le=14)

    @model_validator(mode="after")
    def _complete(self) -> "Goal":
        needed = {
            "time_over_distance": ("distance_m", "target_seconds"), "distance": ("distance_m",),
            "strength": ("exercise", "weight_kg", "reps"), "consistency": ("workouts_per_week",),
        }[self.type]
        missing = [name for name in needed if getattr(self, name) is None]
        if missing:
            raise ValueError(f"a {self.type} goal needs {', '.join(missing)}")
        if self.exercise and resolve_exercise(self.exercise) is None:
            raise ValueError(f"'{self.exercise}' is not in Garmin's exercise catalog; use search_exercises")
        return self


class Phase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Literal["base", "build", "specific", "taper"]
    weekly_volume: list[int] = Field(min_length=1, max_length=MAX_WEEKS)
    workouts_per_week: int = Field(ge=1, le=14)
    focus: str = Field(min_length=3, max_length=300)
    key_workout: str = Field(min_length=3, max_length=200)
    long_workout: Optional[str] = Field(default=None, max_length=200)


class Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    week: int = Field(ge=1, le=MAX_WEEKS)
    test: str = Field(min_length=3, max_length=200)


class PlannedSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: int = Field(ge=0, le=6)
    role: Literal["key", "long", "easy", "other"]
    workout: dict


class Outline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: Goal
    realistic: bool
    assessment: str = Field(min_length=10, max_length=800)
    starts: Literal["this_week", "next_week"] = "next_week"
    phases: list[Phase] = Field(min_length=1, max_length=8)
    checkpoints: list[Checkpoint] = Field(default_factory=list, max_length=12)
    week_one: list[PlannedSession] = Field(min_length=1, max_length=14)


def _sunday(day: date) -> date:
    return day - timedelta(days=week_index(day))


# --- what the athlete really does now ------------------------------------------

def starting_point(session: Session, user_id: int, today: date) -> dict:
    """Measured, from every workout performed in the last four weeks - planned or not, any sport."""
    rows = workout_stats._rows(session, user_id, today - timedelta(days=7 * STARTING_WEEKS - 1), today)
    by_sport = {}
    for sport in sorted({r.sport for r in rows}):
        mine = [r for r in rows if r.sport == sport]
        by_sport[sport] = {
            "workouts_per_week": round(len(mine) / STARTING_WEEKS, 1),
            "minutes_per_week": round(sum(r.seconds for r in mine) / 60 / STARTING_WEEKS),
            "km_per_week": round(sum(r.distance_m for r in mine) / 1000 / STARTING_WEEKS, 1),
        }
    return {
        "measured_on": today.isoformat(),
        "minutes_per_week": round(sum(r.seconds for r in rows) / 60 / STARTING_WEEKS),
        "by_sport": by_sport,
    }


# --- checking a proposal -------------------------------------------------------

def check_template(items: list[PlannedSession], per_week: int) -> tuple[list[dict], list[str]]:
    """The week as stored, and what is wrong with it."""
    template, errors = [], []
    if len(items) != per_week:
        errors.append(f"the week has {len(items)} workouts, but the phase says workouts_per_week {per_week}")
    if sum(i.role == KEY for i in items) > 3:
        errors.append("at most 3 key workouts in a week")
    for index, item in enumerate(items, start=1):
        workout, problems = parse_workout({k: v for k, v in item.workout.items() if k != "date"})
        if workout is None:
            errors += [f"workout {index}: {p}" for p in problems]
            continue
        template.append({"day": item.day, "role": item.role, "spec": workout.model_dump(mode="json", exclude_none=True)})
    return template, errors


def _volume_errors(volumes: list[int]) -> list[str]:
    errors = []
    if volumes[0] != 100:
        errors.append("weekly_volume is a percentage of week one, so the first week is 100")
    for i, volume in enumerate(volumes):
        if not 30 <= volume <= 400:
            errors.append(f"week {i + 1}: volume {volume} is outside 30-400")
        recent = volumes[max(0, i - GROWTH_LOOKBACK_WEEKS):i]
        if recent and volume > max(recent) * MAX_GROWTH + 1:
            errors.append(f"week {i + 1}: volume {volume} grows more than 10% over {max(recent)}")
    return errors


def check(data: dict, start: dict, today: date) -> tuple[Outline, list[dict], date]:
    """(outline, week-one template, first Sunday), or ProgramError with everything to fix at once."""
    try:
        outline = Outline.model_validate(data)
    except ValidationError as exc:
        raise ProgramError([f"{'.'.join(map(str, e['loc']))}: {e['msg'].removeprefix('Value error, ')}" for e in exc.errors()])
    volumes = [v for phase in outline.phases for v in phase.weekly_volume]
    weeks = len(volumes)
    first = _sunday(today) + timedelta(weeks=0 if outline.starts == "this_week" else 1)
    errors = _volume_errors(volumes)
    if not MIN_WEEKS <= weeks <= MAX_WEEKS:
        errors.append(f"a program is {MIN_WEEKS}-{MAX_WEEKS} weeks, this one is {weeks}")
    needed = (_sunday(outline.goal.target_date) - first).days // 7 + 1
    if needed != weeks:
        errors.append(f"the weeks must end on the goal's week: {outline.goal.target_date} is week {needed}, the phases add up to {weeks}")
    if outline.goal.type in ("time_over_distance", "distance") and outline.phases[-1].name != "taper":
        errors.append("the last phase before a distance goal is a taper")
    marks = [0] + sorted(c.week for c in outline.checkpoints) + [weeks]
    if marks[-2] > weeks:
        errors.append("a checkpoint is after the last week")
    if max(b - a for a, b in zip(marks, marks[1:])) > MAX_WEEKS_BETWEEN_CHECKPOINTS:
        errors.append(f"no more than {MAX_WEEKS_BETWEEN_CHECKPOINTS} weeks without a checkpoint")
    template, problems = check_template(outline.week_one, outline.phases[0].workouts_per_week)
    errors += problems
    cap = max(LOWEST_START_CAP_MINUTES, round(start["minutes_per_week"] * MAX_GROWTH))
    minutes = minutes_of([t["spec"] for t in template])
    if minutes > cap:
        errors.append(
            f"week one is {minutes} minutes; the athlete really did {start['minutes_per_week']} a week in the last "
            f"{STARTING_WEEKS}, so it may be up to {cap}"
        )
    if errors:
        raise ProgramError(errors)
    return outline, template, first


# --- proposing, approving, ending -------------------------------------------------

def _with_status(session: Session, user_id: int, status: str) -> Optional[TrainingProgram]:
    return session.exec(
        select(TrainingProgram).where(TrainingProgram.user_id == user_id, TrainingProgram.status == status)
    ).first()


def active(session: Session, user_id: int) -> Optional[TrainingProgram]:
    return _with_status(session, user_id, ACTIVE)


def proposed(session: Session, user_id: int) -> Optional[TrainingProgram]:
    return _with_status(session, user_id, PROPOSED)


def propose(session: Session, user_id: int, data: dict) -> TrainingProgram:
    """Saved for the athlete's one approval. A newer proposal takes the place of one still waiting."""
    today = clock.today()
    start = starting_point(session, user_id, today)
    outline, template, first = check(data, start, today)
    waiting = proposed(session, user_id)
    if waiting is not None:
        waiting.status = REJECTED
        session.add(waiting)
        session.flush()
    last = session.exec(
        select(TrainingProgram.version).where(TrainingProgram.user_id == user_id, TrainingProgram.status.in_((ACTIVE, ENDED)))
        .order_by(col(TrainingProgram.version).desc())
    ).first()
    row = TrainingProgram(
        user_id=user_id, version=(last or 0) + 1, goal=outline.goal.model_dump(mode="json", exclude_none=True),
        outline=outline.model_dump(mode="json", exclude_none=True, exclude={"goal", "week_one", "starts"}),
        starting_point=start, template=template, starts_on=first, weeks=sum(len(p.weekly_volume) for p in outline.phases),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def reject(session: Session, user_id: int, program_id: int) -> bool:
    row = proposed(session, user_id)
    if row is None or row.id != program_id:
        return False
    row.status = REJECTED
    session.add(row)
    session.commit()
    return True


def approve(session: Session, user_id: int, program_id: int) -> Optional[TrainingProgram]:
    """
    None when it is no longer waiting. Approving includes the regular weeks:
    the first is on the calendar at once, each next one on Saturday.
    """
    row = proposed(session, user_id)
    if row is None or row.id != program_id:
        return None
    before = active(session, user_id)
    if before is not None:
        _end(session, before)
        session.flush()
    this_week = _sunday(clock.today())
    if row.starts_on < this_week:
        # Approved a while after it was proposed: the road starts now, and the
        # weeks that passed are gone from its beginning, not its end.
        row.outline = {**row.outline, "phases": _without_first(row.outline["phases"], (this_week - row.starts_on).days // 7)}
        row.weeks = sum(len(p["weekly_volume"]) for p in row.outline["phases"])
        row.starts_on = this_week
    if row.weeks < 1:
        row.status = REJECTED
        session.add(row)
        session.commit()
        return None
    row.status, row.approved_at = ACTIVE, clock.now_utc()
    session.add(row)
    user = session.get(User, user_id)
    user.training_goal = row.goal["title"]
    session.add(user)
    try:
        session.commit()
    except IntegrityError:  # approved twice at the same moment, from two places
        session.rollback()
        return None
    save_week(session, row, row.starts_on)
    return row


def _without_first(phases: list[dict], count: int) -> list[dict]:
    kept = []
    for phase in phases:
        volumes = phase["weekly_volume"][count:]
        count = max(0, count - len(phase["weekly_volume"]))
        if volumes:
            kept.append({**phase, "weekly_volume": volumes})
    return kept


def _week_key(program: TrainingProgram, sunday: date) -> str:
    return f"program-{program.id}-{sunday.isoformat()}"


def _end(session: Session, program: TrainingProgram) -> None:
    """Without committing. Its coming workouts leave the calendar, except those on the watch or changed by hand."""
    program.status, program.ended_at = ENDED, clock.now_utc()
    session.add(program)
    coming = session.exec(
        select(StoredWorkout).where(
            StoredWorkout.user_id == program.user_id, StoredWorkout.status == STATUS_PLANNED,
            col(StoredWorkout.proposal_id).startswith(f"program-{program.id}-"), StoredWorkout.scheduled_for > clock.today(),
        )
    ).all()
    for row in coming:
        if workouts.workout_changes.CHANGED_BY_ATHLETE not in workouts.workout_changes.origin_of(session, row)["origin"]:
            workouts.remove_from_program(session, row)


def end(session: Session, user_id: int) -> bool:
    program = active(session, user_id)
    if program is None:
        return False
    _end(session, program)
    session.commit()
    return True


# --- week by week ---------------------------------------------------------------------

def week_number(program: TrainingProgram, day: date) -> int:
    """1 for the first week; 0 or less before it, above program.weeks after the last."""
    return (_sunday(day) - program.starts_on).days // 7 + 1


def week_of(program: TrainingProgram, day: date) -> Optional[dict]:
    """The outline's line for the week `day` is in. None outside the program."""
    number = week_number(program, day)
    if not 1 <= number <= program.weeks:
        return None
    left = number - 1
    for index, phase in enumerate(program.outline["phases"]):
        if left < len(phase["weekly_volume"]):
            return {
                "week": number, "of": program.weeks, "phase_index": index, "phase": phase["name"],
                "first_of_phase": left == 0, "volume": phase["weekly_volume"][left],
                **{k: phase[k] for k in ("workouts_per_week", "focus", "key_workout", "long_workout") if phase.get(k)},
            }
        left -= len(phase["weekly_volume"])
    return None


def regular_week(program: TrainingProgram, sunday: date) -> list[dict]:
    """The outline's week as dated workouts: [{"role", "spec"}]. Empty outside the program."""
    week = week_of(program, sunday)
    if week is None:
        return []
    return dated_week(program.template, week["volume"] / program.template_volume, sunday)


def minutes_allowed(program: TrainingProgram, week: dict) -> int:
    """How long a new template for `week` may be: what the current one comes to at that week's volume, and a little."""
    regular = dated_week(program.template, week["volume"] / program.template_volume, program.starts_on)
    return round(minutes_of([i["spec"] for i in regular]) * MAX_GROWTH)


def set_template(session: Session, program: TrainingProgram, items: list, week: dict) -> list[str]:
    """A new week to repeat from now on - a new phase, or an approved change. Returns what is wrong, if anything."""
    try:
        parsed = [PlannedSession.model_validate(i) for i in items]
    except ValidationError as exc:
        return [e["msg"] for e in exc.errors()]
    template, errors = check_template(parsed, week["workouts_per_week"])
    if errors:
        return errors
    allowed, minutes = minutes_allowed(program, week), minutes_of([t["spec"] for t in template])
    if minutes > allowed:
        return [f"the week is {minutes} minutes; the outline allows about {allowed}"]
    program.template, program.template_volume, program.template_phase = template, week["volume"], week["phase_index"]
    session.add(program)
    session.commit()
    return []


def saved_week(session: Session, program: TrainingProgram, sunday: date) -> list[StoredWorkout]:
    """This program's workouts of that week, removed ones included."""
    return session.exec(
        select(StoredWorkout).where(
            StoredWorkout.user_id == program.user_id, StoredWorkout.proposal_id == _week_key(program, sunday)
        ).order_by(col(StoredWorkout.scheduled_for), col(StoredWorkout.id))
    ).all()


def save_week(session: Session, program: TrainingProgram, sunday: date) -> list[StoredWorkout]:
    """
    Puts the regular week on the calendar, once: a week already saved is
    returned as it is, with whatever the athlete changed in it. Days that
    passed are left out, and so is a sport they already have that day.
    """
    return saved_week(session, program, sunday) or add_to_week(session, program, sunday, regular_week(program, sunday))


def add_to_week(session: Session, program: TrainingProgram, sunday: date, items: list[dict]) -> list[StoredWorkout]:
    """[{"role", "spec"}], dated by the spec or by "day"."""
    today = clock.today()
    taken = {(w.scheduled_for, w.sport) for w in workouts.scheduled_between(session, program.user_id, sunday, sunday + timedelta(days=6))}
    chosen: list[tuple[str, Workout]] = []
    for item in items:
        spec = item["spec"]
        if "day" in item:
            spec = {**spec, "date": (sunday + timedelta(days=item["day"])).isoformat()}
        workout, _ = parse_workout(spec)
        if workout and workout.date >= today and (workout.date, workout.sport) not in taken:
            chosen.append((item["role"], workout))
    return workouts.save_approved_week(session, program.user_id, chosen, _week_key(program, sunday))


def as_dict(program: TrainingProgram, today: date) -> dict:
    return {
        "status": "approved" if program.status == ACTIVE else "waiting_for_approval", "goal": program.goal,
        "starts_on": program.starts_on.isoformat(), "this_week": week_of(program, today),
        "outline": program.outline, "starting_point": program.starting_point,
        "regular_week": [{"day": t["day"], "role": t["role"], "name": t["spec"]["name"], "sport": t["spec"]["sport"]} for t in program.template],
    }


