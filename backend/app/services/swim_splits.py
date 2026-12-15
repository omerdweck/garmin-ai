"""
A swim broken down the way a swimmer thinks about it: each set the watch
recorded (4x100 is four intervals with rests between), the time of every
pool length inside it, and the time of each 100 m along the way.

Built from the activity's stored detail (activity_detail.build_detail): the
watch's laps (one per interval, a rest is a lap with no distance) and its
pool lengths, which are kept in order. Lengths are matched back to their
interval by distance, so nothing has to be fetched from Garmin again.
"""

from typing import Optional

from app.models.activity import Activity

HUNDRED = 100


def is_swim(activity: Activity) -> bool:
    return "swim" in (activity.activity_type or "")


def _clock(seconds: Optional[float]) -> Optional[str]:
    """m:ss, with tenths only under a minute - how swim times are read."""
    if seconds is None:
        return None
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02d}"


def _pace(seconds: float, meters: float) -> Optional[str]:
    return _clock(seconds / meters * HUNDRED) if meters else None


def _per_hundred(lengths: list[dict]) -> list[dict]:
    """The time of each 100 m in the order swum - rests excluded, like the watch's lengths."""
    out, meters, seconds = [], 0.0, 0.0
    for length in lengths:
        meters += length.get("meters") or 0
        seconds += length.get("seconds") or 0
        if meters >= HUNDRED - 0.5:
            out.append({"hundred": len(out) + 1, "time": _clock(seconds)})
            meters, seconds = 0.0, 0.0
    return out


def swim_breakdown(activity: Activity) -> Optional[dict]:
    """None when this isn't a swim or its detail hasn't been fetched yet."""
    detail = activity.detail or {}
    if not is_swim(activity) or not detail:
        return None
    laps = detail.get("laps") or []
    # The watch also logs each rest as a "length" with time but no distance;
    # counted as swimming it would slow every 100 m it falls into.
    lengths = [x for x in detail.get("lengths") or [] if x.get("meters")]
    pool = next((round(x["meters"]) for x in lengths if x.get("meters")), None)

    sets, queue = [], iter(lengths)
    pending = next(queue, None)
    for lap in laps:
        meters, seconds = lap.get("meters") or 0, lap.get("seconds") or 0
        if meters <= 0:
            if seconds:
                sets.append({"rest": _clock(seconds)})
            continue
        own, covered = [], 0.0
        while pending is not None and covered < meters - 0.5:
            own.append(pending)
            covered += pending.get("meters") or 0
            pending = next(queue, None)
        entry = {
            "interval": sum(1 for s in sets if "interval" in s) + 1,
            "meters": round(meters),
            "time": _clock(seconds),
            "pace_per_100m": _pace(seconds, meters),
            "avg_hr": lap.get("avg_hr"),
        }
        if own:
            entry["lengths"] = [_clock(x.get("seconds")) for x in own]
            strokes = {x.get("stroke") for x in own if x.get("stroke")}
            if len(strokes) == 1:
                entry["stroke"] = strokes.pop()
            swolf = [x["swolf"] for x in own if x.get("swolf")]
            if swolf:
                entry["avg_swolf"] = round(sum(swolf) / len(swolf))
        sets.append({k: v for k, v in entry.items() if v is not None})

    result = {
        "pool_length_m": pool,
        "sets": sets,
        # Covers a continuous swim too: one long lap still gets a time per 100 m.
        "per_100m": _per_hundred(lengths),
    }
    return {k: v for k, v in result.items() if v}
