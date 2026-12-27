"""
Turning a program's template into one dated week. Pure functions: no model and
no database, so the regular week is ready even when the AI is not.
"""

from datetime import date, timedelta

from app.services.workout_schema import ExerciseBlock, Repeat, Step, Workout, estimated_seconds, parse_workout

KEY, LONG, EASY, OTHER = "key", "long", "easy", "other"
ROLES = (KEY, LONG, EASY, OTHER)

# The part of a workout that carries its volume. A warm-up stays a warm-up.
SCALED_KINDS = ("interval", "other")
ROUND_METERS = {"running": 100, "walking": 100, "hiking": 100, "cycling": 500}


def _rounded(value: float, unit: int) -> int:
    return max(unit, int(value / unit + 0.5) * unit)


def _scale_step(step: Step, workout: Workout, factor: float) -> Step:
    if step.kind not in SCALED_KINDS:
        return step
    if step.end == "distance" and step.meters:
        unit = workout.pool_length_m or ROUND_METERS.get(workout.sport, 100)
        return step.model_copy(update={"meters": _rounded(step.meters * factor, unit)})
    if step.end == "time" and step.seconds:
        return step.model_copy(update={"seconds": _rounded(step.seconds * factor, 60 if step.seconds >= 300 else 5)})
    return step


def scaled(spec: dict, factor: float) -> dict:
    """The same workout with about `factor` of its volume. Intensity is never touched."""
    workout, _ = parse_workout(spec)
    if workout is None or factor == 1:
        return spec
    steps = []
    for item in workout.steps:
        if isinstance(item, ExerciseBlock):
            steps.append(item.model_copy(update={"sets": min(10, max(1, round(item.sets * factor)))}))
        elif isinstance(item, Repeat):
            steps.append(item.model_copy(update={"times": min(50, max(2, round(item.times * factor)))}))
        else:
            steps.append(_scale_step(item, workout, factor))
    result = workout.model_copy(update={"steps": steps}).model_dump(mode="json", exclude_none=True)
    return result if parse_workout(result)[0] else spec


def minutes_of(specs: list[dict]) -> int:
    total = 0
    for spec in specs:
        workout, _ = parse_workout(spec)
        total += estimated_seconds(workout) if workout else 0
    return round(total / 60)


def dated_week(template: list[dict], factor: float, sunday: date) -> list[dict]:
    """[{"role", "spec"}], each spec with its date, in day order."""
    week = []
    for item in sorted(template, key=lambda i: i["day"]):
        spec = scaled(item["spec"], factor)
        week.append({"role": item["role"], "spec": {**spec, "date": (sunday + timedelta(days=item["day"])).isoformat()}})
    return week
