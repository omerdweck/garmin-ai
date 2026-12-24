"""
"Make today easier": the alert's button, without asking the coach.

The easier version is fixed and predictable - one steady block, shorter than
planned and in heart-rate zone 2 where the sport has one - so the member
knows what the button does before pressing it, and gets it in seconds.
Strength and class-like workouts are not offered it: there is no honest
one-size "easier" for a list of exercises.
"""

from app.services.workout_schema import ALLOWED_TARGETS, Step, Target, Workout, estimated_seconds

EASE_SPORTS = {"running", "walking", "hiking", "cycling", "swimming"}
EASY_PREFIX = "קל: "
SHARE_OF_PLANNED = 0.6
MIN_MINUTES, MAX_MINUTES = 20, 60


def can_ease(workout: Workout) -> bool:
    return workout.sport in EASE_SPORTS and not workout.name.startswith(EASY_PREFIX)


def easier(workout: Workout) -> Workout:
    planned = estimated_seconds(workout) / 60
    minutes = round(planned * SHARE_OF_PLANNED / 5) * 5
    # Never longer than what was planned, however short that was.
    minutes = min(max(minutes, MIN_MINUTES), MAX_MINUTES, max(int(planned), 5))
    target = Target(type="heart_rate_zone", zone=2) if "heart_rate_zone" in ALLOWED_TARGETS[workout.sport] else Target()
    return Workout(
        sport=workout.sport,
        name=(EASY_PREFIX + workout.name)[:60],
        description=f"גרסה קלה של {workout.name}"[:300],
        date=workout.date,
        pool_length_m=workout.pool_length_m,
        steps=[Step(kind="interval", end="time", seconds=minutes * 60, target=target)],
    )
