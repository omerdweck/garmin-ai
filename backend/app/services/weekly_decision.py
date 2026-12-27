"""
What to do about next week. Pure: what was measured in, one decision out.

Only what was done and today's body count. Nothing here is planned load or a
forecast. A warning from the body comes first, then a week that keeps turning
out different from the plan, and only then moving up.
"""

from dataclasses import dataclass, field
from typing import Optional

CONTINUE, ADVANCE, EASE, ADAPT, NO_INFO = "continue", "advance", "ease", "adapt", "no_info"

# This week's performed load against the average of the four before it.
LOAD_JUMP = 1.3
KEY_WORKOUTS = 3
# A next week already this much below what was performed is easy enough.
ALREADY_EASY = 0.8


@dataclass(frozen=True)
class Progress:
    """One measure of the goal's sport, four weeks against the four before. `change` above 0 is better."""

    name: str
    before: float
    now: float
    change: float
    threshold: float

    @property
    def direction(self) -> int:
        return 0 if abs(self.change) < self.threshold else 1 if self.change > 0 else -1


@dataclass(frozen=True)
class Signals:
    missing: Optional[str] = None  # why there isn't enough to go by
    progress: tuple[Progress, ...] = ()
    key_good: int = 0  # of the last three key workouts performed
    key_bad: int = 0
    load_ratio: Optional[float] = None
    recovery_good: bool = False
    body_warnings: tuple[tuple[str, str], ...] = ()  # (code, in words)
    # (this week, last week), inside the program
    missed: tuple[int, int] = (0, 0)
    extras: tuple[int, int] = (0, 0)
    extra_before_bad_key: bool = False
    performed_minutes: int = 0  # a week, on average over the last four


@dataclass(frozen=True)
class Week:
    """Next week as the outline has it."""

    minutes: int
    easier_than_this: bool = False  # a recovery week or a taper


@dataclass(frozen=True)
class Decision:
    kind: str
    reason: str
    because: tuple[str, ...] = field(default=())


def decide(signals: Signals, week: Week, *, recent_increase: bool = False, turned_down: frozenset[str] = frozenset()) -> Decision:
    """
    `recent_increase`: an approved step up less than two weeks ago.
    `turned_down`: reasons proposed and not taken in the last two weeks.
    """
    found = _decide(signals, week, recent_increase)
    if found.reason in turned_down:
        return Decision(CONTINUE, f"already_offered:{found.reason}")
    return found


def _decide(s: Signals, week: Week, recent_increase: bool) -> Decision:
    if s.missing:
        return Decision(NO_INFO, s.missing)
    jumped = s.load_ratio is not None and s.load_ratio >= LOAD_JUMP
    down = [p for p in s.progress if p.direction < 0]
    up = [p for p in s.progress if p.direction > 0]
    keys_missed, keys_met = s.key_bad >= 2, s.key_good >= KEY_WORKOUTS and not s.key_bad
    already_easy = bool(s.performed_minutes) and week.minutes <= s.performed_minutes * ALREADY_EASY

    if s.body_warnings:
        if already_easy:
            return Decision(CONTINUE, "easy_week_ahead", tuple(text for _, text in s.body_warnings))
        return Decision(EASE, f"body:{s.body_warnings[0][0]}", tuple(text for _, text in s.body_warnings))
    if len(down) + keys_missed + jumped >= 2 and not already_easy:
        because = [p.name for p in down] + ["key_workouts"] * keys_missed + ["load_jump"] * jumped
        return Decision(EASE, "level", tuple(because))

    if s.extra_before_bad_key:
        return Decision(ADAPT, "order")
    if s.missed[0] >= 1 and s.missed[0] == s.missed[1] and not down:
        return Decision(ADAPT, "fewer")
    if s.extras[0] >= 1 and s.extras[1] >= 1 and s.recovery_good and not jumped:
        return Decision(ADAPT, "include_extra")

    from_the_sport = [p.name for p in up] + ["key_workouts"] * keys_met
    if from_the_sport and s.recovery_good and not (jumped or down or s.key_bad or recent_increase or week.easier_than_this):
        return Decision(ADVANCE, "progress", tuple(from_the_sport))
    return Decision(CONTINUE, "steady")
