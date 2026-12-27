"""
Did the athlete keep to the conditions set before the workout? Pure
functions: the planned workout and what the watch measured in, a verdict
and the comparisons behind it out. The AI explains this result; it never
decides it.

Two rules run through all of it:
  - a deviation has a direction. Six km instead of five is "more", not a
    failure; an easy run done too fast is a failure to keep it easy.
  - what was not measured is "unknown", never "not met".

Units as in workout_schema: metres, seconds, seconds per km, watts, kg.
"""

from dataclasses import dataclass
from typing import Optional

from app.services.workout_schema import (
    ExerciseBlock, Repeat, Step, Workout, estimated_seconds, resolve_exercise,
)

# Raised when the rules change, so a stored verdict says which ones made it.
RULES_VERSION = 1

MET, MORE, PARTIAL, NOT_MET, UNKNOWN = "met", "more", "partial", "not_met", "unknown"
LESS, HARDER, EASIER = "less", "harder", "easier"

# Starting values, to be tuned on real workouts.
AMOUNT = 0.05
PACE_SECONDS = {"walking": 10, "hiking": 10, "swimming": 20}  # per km; 20 is 2 s per 100 m
DEFAULT_PACE_SECONDS = 5
HEART_BEATS = 3
RATE = 0.05  # power and cadence
REPS = 1
# Steps timed and ran by feel mixed: only an estimate of the length exists.
ROUGH_AMOUNT = 0.15
# Below half of the planned amount the workout did not really happen.
BARELY = 0.5
# The heart takes a couple of minutes to show how hard the legs work.
MIN_HEART_RATE_SECONDS = 120
# A lap is pressed by hand and measured by GPS: short steps need absolute slack.
LAP_SLACK_SECONDS, LAP_SLACK_METERS = 3, 15

WORK = {"interval", "other"}
MEASURE = {
    "pace": "pace", "heart_rate": "heart_rate", "heart_rate_zone": "heart_rate",
    "power": "power", "power_ftp_pct": "power", "cadence": "cadence",
}


@dataclass
class Performed:
    meters: Optional[float] = None
    seconds: Optional[float] = None
    avg_hr: Optional[float] = None
    avg_power: Optional[float] = None
    avg_cadence: Optional[float] = None
    laps: Optional[list] = None   # activity_detail laps
    sets: Optional[list] = None   # Garmin's exerciseSets
    zones: Optional[list] = None  # activity_detail zones
    manual: bool = False


# --- laps onto steps ----------------------------------------------------------------

def _expanded(workout: Workout) -> list[Step]:
    steps: list[Step] = []
    for item in workout.steps:
        if isinstance(item, Repeat):
            steps += item.steps * item.times
        elif isinstance(item, Step):
            steps.append(item)
    return steps


def _merged(laps: list[dict]) -> dict:
    """Several laps as one: amounts added, averages weighted by time."""
    total = {"meters": sum(x.get("meters") or 0 for x in laps), "seconds": sum(x.get("seconds") or 0 for x in laps)}
    for key in ("avg_hr", "power", "cadence"):
        known = [(x[key], x.get("seconds") or 0) for x in laps if x.get(key)]
        weight = sum(w for _, w in known)
        total[key] = sum(v * w for v, w in known) / weight if weight else None
    return total


def align(steps: list[Step], laps: list[dict], sport: str) -> Optional[list[tuple[Step, Optional[dict]]]]:
    """
    Each step with the lap (or laps - the watch also marks every kilometre by
    itself) that belong to it; None for a step that was not reached. Returns
    None altogether when the laps don't line up with the steps: then nobody
    knows which part was which, and only the totals may be compared.
    """
    if len(steps) > 1 and len(laps) < 2:
        return None
    result: list[tuple[Step, Optional[dict]]] = []
    i = 0
    for step in steps:
        if step.kind == "rest" and sport == "swimming":
            # A pool watch records the rest as a lap of no distance, or not at all.
            resting = i < len(laps) and not laps[i].get("meters")
            result.append((step, _merged([laps[i]]) if resting else None))
            i += resting
            continue
        if i >= len(laps):
            result.append((step, None))
            continue
        if step.end == "lap_button":
            result.append((step, _merged([laps[i]])))
            i += 1
            continue
        by_distance = step.end == "distance"
        key, goal = ("meters", step.meters) if by_distance else ("seconds", step.seconds)
        slack = max(goal * AMOUNT, LAP_SLACK_METERS if by_distance else LAP_SLACK_SECONDS)
        first, amount = i, 0.0
        while i < len(laps) and amount < goal - slack:
            amount += laps[i].get(key) or 0
            i += 1
        if amount > goal + slack:
            return None
        # Ran out of laps in the middle of a step: it was not completed.
        result.append((step, _merged(laps[first:i]) if amount >= goal - slack else None))
    return result


# --- one target ------------------------------------------------------------------------

def _bounds(target, zones: Optional[list], ftp: Optional[int]) -> Optional[tuple[float, float]]:
    if target.type == "heart_rate_zone":
        lows = {z["zone"]: z["low"] for z in zones or [] if z.get("zone") and z.get("low")}
        if target.zone not in lows:
            return None
        return lows[target.zone], lows[target.zone + 1] - 1 if target.zone + 1 in lows else float("inf")
    if target.type == "power_ftp_pct":
        return (ftp * target.low / 100, ftp * target.high / 100) if ftp else None
    return target.low, target.high


def _against(step: Step, lap: dict, sport: str, zones, ftp) -> dict:
    """One step's target against its lap: what was asked, what was measured, met/harder/easier/unknown."""
    kind = MEASURE[step.target.type]
    bounds = _bounds(step.target, zones, ftp)
    seconds, meters = lap.get("seconds") or 0, lap.get("meters") or 0
    actual = {
        "pace": seconds / meters * 1000 if seconds and meters else None,
        "heart_rate": lap.get("avg_hr") if seconds >= MIN_HEART_RATE_SECONDS else None,
        "power": lap.get("power"), "cadence": lap.get("cadence"),
    }[kind]
    entry = {"what": kind, "low": None, "high": None, "actual": round(actual) if actual else None, "status": UNKNOWN}
    if bounds is None:
        return entry
    low, high = bounds
    entry["low"], entry["high"] = round(low), round(high) if high != float("inf") else None
    if not actual:
        return entry
    grace_low, grace_high = {
        "pace": (PACE_SECONDS.get(sport, DEFAULT_PACE_SECONDS),) * 2,
        "heart_rate": (HEART_BEATS,) * 2,
    }.get(kind, (low * RATE, high * RATE))
    if low - grace_low <= actual <= high + grace_high:
        entry["status"] = MET
    else:
        # Fewer seconds per km is harder; fewer beats or watts is easier.
        entry["status"] = HARDER if (actual < low) == (kind == "pace") else EASIER
    return entry


# --- amounts ----------------------------------------------------------------------------

def _amount(what: str, planned: float, actual: Optional[float], tolerance: float = AMOUNT, slack: float = 0) -> dict:
    entry = {"what": what, "planned": round(planned, 1), "actual": round(actual, 1) if actual else None, "status": UNKNOWN}
    if actual:
        allowed = max(planned * tolerance, slack)
        entry["status"] = MORE if actual > planned + allowed else LESS if actual < planned - allowed else MET
    return entry


def planned_amounts(workout: Workout) -> tuple[Optional[float], Optional[float]]:
    """(metres, seconds) the plan fixes exactly; None for what it leaves open."""
    steps = [s for s in _expanded(workout) if not (s.kind == "rest" and workout.sport == "swimming")]
    if not steps or any(isinstance(item, ExerciseBlock) for item in workout.steps):
        return None, None
    if all(s.end == "distance" for s in steps):
        return float(sum(s.meters for s in steps)), None
    if all(s.end == "time" for s in steps):
        return None, float(sum(s.seconds for s in steps))
    return None, None


def _totals(workout: Workout, done: Performed) -> list[dict]:
    meters, seconds = planned_amounts(workout)
    if meters:
        return [_amount("distance", meters, done.meters)]
    if seconds:
        return [_amount("duration", seconds, done.seconds)]
    steps = _expanded(workout)
    if steps and workout.sport != "strength" and not any(s.end == "lap_button" for s in steps):
        return [{**_amount("duration", estimated_seconds(workout), done.seconds, ROUGH_AMOUNT), "rough": True}]
    return []


# --- strength ------------------------------------------------------------------------------

def _category(entry: dict) -> Optional[str]:
    guesses = [e for e in entry.get("exercises") or [] if e.get("category")]
    return max(guesses, key=lambda e: e.get("probability") or 0)["category"] if guesses else None


def _mean(values: list) -> Optional[float]:
    known = [v for v in values if v]
    return sum(known) / len(known) if known else None


def _strength(workout: Workout, done: Performed) -> list[dict]:
    blocks = [item for item in workout.steps if isinstance(item, ExerciseBlock)]
    if not blocks:
        return []
    active = [s for s in done.sets or [] if s.get("setType") == "ACTIVE"]
    checks = [_amount("sets", sum(b.sets for b in blocks), len(active), 0)]

    # By Garmin's category, not by name: that is what the watch recognises.
    # Two squat variations are compared together, as it can't tell them apart.
    by_category: dict[str, list[ExerciseBlock]] = {}
    for block in blocks:
        by_category.setdefault((resolve_exercise(block.exercise) or {}).get("category", block.exercise), []).append(block)
    for category, planned in by_category.items():
        mine = [s for s in active if _category(s) == category]
        name = " / ".join(dict.fromkeys(b.exercise for b in planned))

        def average(field: str) -> Optional[float]:
            values = [(getattr(b, field), b.sets) for b in planned if getattr(b, field)]
            return sum(v * n for v, n in values) / sum(n for _, n in values) if values else None

        reps, weight = average("reps"), average("weight_kg")
        if reps:
            checks.append({**_amount("reps", reps, _mean([s.get("repetitionCount") for s in mine]), 0, REPS), "exercise": name})
        if weight:
            grams = _mean([s.get("weight") for s in mine])
            checks.append({**_amount("weight", weight, grams / 1000 if grams else None), "exercise": name})
    return checks


# --- the whole workout -----------------------------------------------------------------------

def _summary(entries: list[dict]) -> list[dict]:
    """One line per kind of target: "4 of 6 in range, two slower"."""
    result = []
    for kind in dict.fromkeys(e["what"] for e in entries):
        known = [e["status"] for e in entries if e["what"] == kind and e["status"] != UNKNOWN]
        harder, easier, met = known.count(HARDER), known.count(EASIER), known.count(MET)
        status = UNKNOWN if not known else MET if met == len(known) else HARDER if harder >= easier else EASIER
        line = {"what": kind, "met": met, "of": len(known), "harder": harder, "easier": easier, "status": status}
        ranges = {(e.get("low"), e.get("high")) for e in entries if e["what"] == kind}
        if len(ranges) == 1 and ranges != {(None, None)}:
            line["low"], line["high"] = ranges.pop()
            if len(known) == 1:
                line["actual"] = next(e["actual"] for e in entries if e["what"] == kind and e["status"] != UNKNOWN)
        result.append(line)
    return result


def check(workout: Workout, done: Performed, ftp: Optional[int] = None) -> dict:
    """{"verdict", "checks", "segments", "notes"} - see the module's docstring."""
    sport, steps, notes = workout.sport, _expanded(workout), []
    checks = _totals(workout, done) + _strength(workout, done)
    segments: list[dict] = []
    targeted = [s for s in steps if s.target.type != "none"]
    compared: list[tuple[Step, dict]] = []

    if done.manual:
        notes.append("manual")
        targeted = []
    elif sport != "strength":
        # Zero-length laps are a slip of the finger - except a rest in the pool.
        laps = [x for x in done.laps or [] if x.get("seconds")]
        aligned = align(steps, laps, sport) if laps else None
        whole = {"meters": done.meters, "seconds": done.seconds, "avg_hr": done.avg_hr,
                 "power": done.avg_power, "cadence": done.avg_cadence}
        if len(steps) == 1:
            # The averages of the whole workout are the step's own.
            compared = [(s, _against(s, whole, sport, done.zones, ftp)) for s in targeted]
        elif aligned is None:
            notes.append("laps_do_not_fit" if laps else "no_laps")
            # With rests in it, the average of the whole workout is not the
            # pace of the efforts, and comparing it would invent a failure.
            same = len({(s.kind == "rest", s.target.model_dump_json()) for s in steps}) == 1
            if targeted and same:
                compared = [(targeted[0], _against(targeted[0], whole, sport, done.zones, ftp))]
            elif targeted:
                compared = [(s, {"what": MEASURE[s.target.type], "status": UNKNOWN}) for s in targeted]
        else:
            reps = [found for s, found in aligned if s.kind == "interval"]
            if len(reps) > 1:
                checks.append(_amount("repetitions", len(reps), sum(r is not None for r in reps), 0))
                if not any(reps):
                    checks[-1].update(actual=0, status=LESS)
            for number, (step, found) in enumerate(aligned, 1):
                entry = {"n": number, "kind": step.kind}
                if found is not None:
                    entry.update(meters=round(found["meters"]) or None, seconds=round(found["seconds"]))
                    if step.target.type != "none":
                        against = _against(step, found, sport, done.zones, ftp)
                        # Slower than asked between the efforts, or in the warm-up, breaks nothing.
                        if step.kind not in WORK and against["status"] == EASIER:
                            against["status"] = MET
                        compared.append((step, against))
                        entry.update(against)
                segments.append({**entry, "done": found is not None})

    # The work decides. A warm-up a little too quick does not spoil a
    # workout - unless the warm-up's target is the only one there is.
    work = [e for s, e in compared if s.kind in WORK] or [e for _, e in compared]
    checks += _summary(work)
    return {"verdict": _verdict(checks, bool(targeted), work), "checks": checks, "segments": segments, "notes": notes}


MAIN = {"distance", "duration", "repetitions", "sets"}


def _verdict(checks: list[dict], targeted: bool, work: list[dict]) -> str:
    amounts = [c for c in checks if "planned" in c and c["status"] != UNKNOWN]
    measured = [e["status"] for e in work if e["status"] != UNKNOWN]
    if any(c["what"] in MAIN and c["actual"] < c["planned"] * BARELY for c in amounts):
        return NOT_MET
    if not amounts and not measured:
        return UNKNOWN
    if measured and MET not in measured:
        return NOT_MET
    if any(c["status"] == LESS for c in amounts) or any(s != MET for s in measured):
        return PARTIAL
    if targeted and not measured:
        return UNKNOWN  # the right length, but nobody measured what mattered
    return MORE if any(c["status"] == MORE for c in amounts) else MET
