"""
Changing next week within limits. Pure: the week in, the changed week out,
with every change in words. The limits are here and not in a prompt, so no
answer of any model can go past them.
"""

from dataclasses import dataclass, field
from typing import Optional

from app.services.activity_numbers import mm_ss
from app.services.program_week import EASY, KEY, LONG, OTHER, minutes_of, scaled
from app.services.weekly_decision import ADAPT, ADVANCE, EASE, Decision
from app.services.workout_schema import ExerciseBlock, Repeat, Step, Workout, parse_workout

MAX_VOLUME_GROWTH = 1.10
PACE_STEP = 5            # seconds per km
SWIM_PACE_STEP = 20      # seconds per km: 2 per 100 m
POWER_STEP = 0.03
WEIGHT_STEP = 0.05

BODY_FACTOR = 0.7
LEVEL_FACTOR = (0.6, 0.9)


@dataclass
class Item:
    """One workout of next week. `id`: its row on the calendar, None for one not there yet."""

    id: Optional[int]
    day: int
    role: str
    spec: dict


@dataclass
class Adjusted:
    items: list[Item] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    # Whether the weeks after it start from this one too.
    lasting: bool = True


def _with_steps(workout: Workout, change) -> Optional[dict]:
    """The workout with change(step) in place of every working step. None if that made it invalid."""
    steps = [
        item.model_copy(update={"steps": [change(s) for s in item.steps]}) if isinstance(item, Repeat) else change(item)
        for item in workout.steps
    ]
    spec = workout.model_copy(update={"steps": steps}).model_dump(mode="json", exclude_none=True)
    return spec if parse_workout(spec)[0] else None


def _target(workout: Workout) -> Optional[str]:
    """The first pace, power or weight a person would quote."""
    for item in workout.steps:
        for step in item.steps if isinstance(item, Repeat) else [item]:
            if isinstance(step, ExerciseBlock):
                if step.weight_kg:
                    return f"{step.weight_kg:g} ק\"ג"
            elif step.kind == "interval" and step.target.type == "pace":
                per = 10 if workout.sport == "swimming" else 1
                unit = "ל־100 מ'" if per == 10 else "לק\"מ"
                return f"{mm_ss(step.target.low / per)}–{mm_ss(step.target.high / per)} {unit}"
            elif step.kind == "interval" and step.target.type in ("power", "power_ftp_pct"):
                unit = "ואט" if step.target.type == "power" else "% FTP"
                return f"{step.target.low:g}–{step.target.high:g} {unit}"
    return None


def intensity(spec: dict, up: bool) -> Optional[dict]:
    """One step harder or easier. None when the workout has nothing to change (heart rate, free running)."""
    workout, _ = parse_workout(spec)
    if workout is None:
        return None
    sign = 1 if up else -1

    def change(step):
        if isinstance(step, ExerciseBlock):
            if not step.weight_kg:
                return step
            # The nearest plate that stays inside the limit.
            exact = step.weight_kg * (1 + sign * WEIGHT_STEP)
            for plate in (2.5, 0.5):
                new = int(exact / plate) * plate if up else -int(-exact / plate) * plate
                if (new > step.weight_kg) if up else (new < step.weight_kg):
                    return step.model_copy(update={"weight_kg": new})
            return step
        if not isinstance(step, Step) or step.kind != "interval":
            return step
        target = step.target
        if target.type == "pace":
            by = SWIM_PACE_STEP if workout.sport == "swimming" else PACE_STEP
            new = {"low": target.low - sign * by, "high": target.high - sign * by}
        elif target.type in ("power", "power_ftp_pct"):
            new = {k: float(int(getattr(target, k) * (1 + sign * POWER_STEP) + (0 if up else 0.999))) for k in ("low", "high")}
        else:
            return step
        return step.model_copy(update={"target": target.model_copy(update=new)})

    changed = _with_steps(workout, change)
    # Against the parsed one: a spec may leave defaults out.
    same = workout.model_dump(mode="json", exclude_none=True)["steps"]
    return changed if changed and changed["steps"] != same else None


def _size(spec: dict) -> str:
    from app.services.workout_changes import size_of

    size = size_of(spec)
    if size.get("km"):
        return f"{size['km']:g} ק\"מ"
    return f"{size['sets']} סטים" if size.get("sets") else f"{size.get('minutes', 0)} דק'"


def _resized(item: Item, spec: dict, lines: list[str]) -> Item:
    before, after = _size(item.spec), _size(spec)
    if before != after:
        lines.append(f"{item.spec['name']}: {after} במקום {before}")
    return Item(item.id, item.day, item.role, spec)


def _retargeted(item: Item, up: bool, lines: list[str]) -> Item:
    spec = intensity(item.spec, up)
    if spec is None:
        return item
    lines.append(f"{item.spec['name']}: {_target(parse_workout(spec)[0])} במקום {_target(parse_workout(item.spec)[0])}")
    return Item(item.id, item.day, item.role, spec)


def advance(week: list[Item], performed_minutes: int) -> Adjusted:
    """One key workout a step harder, and the long one up to 10% longer."""
    out, items = Adjusted(), list(week)
    key = next((i for i, item in enumerate(items) if item.role == KEY and intensity(item.spec, True)), None)
    if key is not None:
        items[key] = _retargeted(items[key], True, out.lines)
    long = next((i for i, item in enumerate(items) if item.role == LONG), None)
    if long is not None:
        total = minutes_of([i.spec for i in items])
        mine = minutes_of([items[long].spec])
        room = performed_minutes * MAX_VOLUME_GROWTH - (total - mine)
        spec = scaled(items[long].spec, MAX_VOLUME_GROWTH)
        if minutes_of([spec]) <= room:
            items[long] = _resized(items[long], spec, out.lines)
    out.items = items
    return out


def ease(week: list[Item], performed_minutes: int, from_body: bool) -> Adjusted:
    """Shorter all over, and the key workout a step easier. A tired body gets one easy week; a lower level, a new start."""
    regular = minutes_of([i.spec for i in week])
    low, high = LEVEL_FACTOR
    factor = BODY_FACTOR if from_body else min(high, max(low, performed_minutes / regular if regular else high))
    out = Adjusted(lasting=not from_body)
    eased = False
    for item in week:
        new = _resized(item, scaled(item.spec, factor), out.lines)
        if item.role == KEY and not eased:
            new, eased = _retargeted(new, False, out.lines), True
        out.items.append(new)
    return out


def fewer(week: list[Item], count: int, missed_names: set[str]) -> Adjusted:
    """As many workouts as are really done. The key workout stays, and what was missed goes first."""
    order = {EASY: 0, OTHER: 1, LONG: 2}
    can_go = sorted(
        (i for i in week if i.role != KEY), key=lambda i: (i.spec["name"] not in missed_names, order.get(i.role, 1))
    )[: min(count, len(week) - 1)]
    gone = {id(i) for i in can_go}
    return Adjusted([i for i in week if id(i) not in gone], [f"בלי {i.spec['name']}" for i in can_go])


def include_extra(week: list[Item], extra: dict, performed_minutes: int) -> Adjusted:
    """The workout they keep adding becomes part of the week, inside what they already do - not on top of it."""
    spec = {"sport": extra["sport"], "name": extra["name"], "steps": [{"kind": "other", "end": "time", "seconds": extra["minutes"] * 60}]}
    if extra["sport"] == "swimming":
        spec["pool_length_m"] = 25
    if parse_workout(spec)[0] is None:
        return Adjusted(list(week))
    out = Adjusted(lines=[f"{extra['name']} נכנס לתוכנית, {extra['minutes']} דק'"])
    regular = minutes_of([i.spec for i in week])
    room = performed_minutes * MAX_VOLUME_GROWTH - extra["minutes"]
    factor = min(1.0, room / regular) if regular else 1.0
    # Trimming is for the easy ones; key and long keep their purpose.
    out.items = [
        _resized(i, scaled(i.spec, max(0.7, factor)), out.lines) if factor < 1 and i.role in (EASY, OTHER) else i for i in week
    ] + [Item(None, extra["day"], OTHER, spec)]
    return out


def reorder(week: list[Item], extra_day: Optional[int]) -> Adjusted:
    """The key workout moves to a day with nothing the day before, if there is one."""
    from app.models.plan_session import DAY_NAMES_HE

    key = next((i for i in week if i.role == KEY), None)
    if key is None:
        return Adjusted(list(week))
    busy = {i.day for i in week if i is not key} | ({extra_day} if extra_day is not None else set())
    free = [d for d in range(7) if d not in busy and d - 1 not in busy and d != key.day]
    if not free:
        return Adjusted(list(week))
    day = min(free, key=lambda d: abs(d - key.day))
    moved = Item(key.id, day, key.role, key.spec)
    return Adjusted([moved if i is key else i for i in week], [f"{key.spec['name']}: יום {DAY_NAMES_HE[day]} במקום יום {DAY_NAMES_HE[key.day]}"])


def adjust(decision: Decision, week: list[Item], performed_minutes: int, missed: int = 0,
           missed_names: frozenset = frozenset(), extra: Optional[dict] = None) -> Optional[Adjusted]:
    """The proposal for a decision, or None when there is nothing to propose."""
    if decision.kind == ADVANCE:
        out = advance(week, performed_minutes)
    elif decision.kind == EASE:
        out = ease(week, performed_minutes, decision.reason.startswith("body:"))
    elif decision.kind == ADAPT and decision.reason == "fewer":
        out = fewer(week, missed, set(missed_names))
    elif decision.kind == ADAPT and decision.reason == "include_extra" and extra:
        out = include_extra(week, extra, performed_minutes)
    elif decision.kind == ADAPT and decision.reason == "order":
        out = reorder(week, extra["day"] if extra else None)
    else:
        return None
    return out if out.lines else None
