"""
The coach can see a swim set by set: 4x100 is four intervals, each with its
time and its pool lengths, and every 100 m has its own time.
"""

import json
from unittest.mock import patch

from app.core.claude_client import TOOLS, _execute_tool
from app.services.post_workout import workout_facts
from app.services.swim_splits import swim_breakdown


def _length(seconds, swolf=None):
    return {"seconds": seconds, "meters": 25, "stroke": "freestyle", "strokes": 15, "swolf": swolf}


def _four_by_hundred():
    """A 4x100 in a 25 m pool with 20 s rests, the way build_detail stores it."""
    laps, lengths = [], []
    for i, times in enumerate([(20, 21, 21, 22), (21, 22, 22, 23), (22, 22, 23, 23), (19, 20, 20, 21)]):
        laps.append({"index": len(laps) + 1, "meters": 100, "seconds": float(sum(times)), "avg_hr": 140 + i})
        lengths += [_length(float(t), swolf=t + 15) for t in times]
        if i < 3:
            laps.append({"index": len(laps) + 1, "meters": 0, "seconds": 20.0})
    for n, length in enumerate(lengths, start=1):
        length["index"] = n
    return {"version": 3, "laps": laps, "lengths": lengths, "splits": [], "points": {}}


def _swim(make_activity, user, **fields):
    defaults = {"activity_type": "lap_swimming", "activity_name": "שחייה", "distance_meters": 400.0,
                "duration_seconds": 400.0, "garmin_activity_id": 555, "detail": _four_by_hundred()}
    return make_activity(user, **{**defaults, **fields})


def test_a_four_by_hundred_is_four_intervals_with_rests(make_user, make_activity):
    swim = swim_breakdown(_swim(make_activity, make_user()))
    intervals = [s for s in swim["sets"] if "interval" in s]
    rests = [s for s in swim["sets"] if "rest" in s]
    assert [i["time"] for i in intervals] == ["1:24", "1:28", "1:30", "1:20"]
    assert [i["lengths"] for i in intervals][0] == ["20.0s", "21.0s", "21.0s", "22.0s"]
    assert intervals[3]["pace_per_100m"] == "1:20" and intervals[0]["avg_hr"] == 140
    assert intervals[0]["stroke"] == "freestyle" and intervals[0]["avg_swolf"] == 36
    assert [r["rest"] for r in rests] == ["20.0s"] * 3
    assert swim["pool_length_m"] == 25
    assert [h["time"] for h in swim["per_100m"]] == ["1:24", "1:28", "1:30", "1:20"]


def test_a_continuous_swim_still_has_a_time_per_hundred(make_user, make_activity):
    detail = _four_by_hundred()
    detail["laps"] = [{"index": 1, "meters": 400, "seconds": 352.0}]
    swim = swim_breakdown(_swim(make_activity, make_user(), detail=detail))
    assert len(swim["sets"]) == 1 and len(swim["sets"][0]["lengths"]) == 16
    assert [h["time"] for h in swim["per_100m"]] == ["1:24", "1:28", "1:30", "1:20"]


def test_not_a_swim_or_not_fetched_yet(make_user, make_activity):
    me = make_user()
    assert swim_breakdown(make_activity(me, detail={"laps": []})) is None
    assert swim_breakdown(_swim(make_activity, me, detail=None)) is None


def test_the_coach_tool_returns_the_sets(session, make_user, make_activity):
    me = make_user()
    activity = _swim(make_activity, me)
    assert "get_activity_splits" in {t["name"] for t in TOOLS}
    result = json.loads(_execute_tool(session, me, "get_activity_splits", {"activity_id": activity.id}))
    assert result["workout"]["id"] == activity.id
    assert len([s for s in result["swim"]["sets"] if "interval" in s]) == 4


def test_the_coach_tool_fetches_missing_detail(session, make_user, make_activity):
    me = make_user()
    activity = _swim(make_activity, me, detail=None)
    with patch("app.celery_app.celery_app.send_task") as send:
        result = json.loads(_execute_tool(session, me, "get_activity_splits", {"activity_id": activity.id}))
    assert result["status"] == "loading"
    send.assert_called_once_with("app.tasks.fetch_activity_detail_task", args=[activity.id])


def test_a_run_gets_its_kilometres(session, make_user, make_activity):
    me = make_user()
    run = make_activity(me, garmin_activity_id=777, detail={
        "split_meters": 1000,
        "splits": [{"index": 1, "meters": 1000, "seconds": 300.0, "pace": 300.0, "avg_hr": 150}],
        "laps": [{"index": 1, "meters": 1000, "seconds": 300.0, "avg_hr": 150}],
    })
    result = json.loads(_execute_tool(session, me, "get_activity_splits", {"activity_id": run.id}))
    assert result["splits"][0]["pace"] == "5:00" and result["laps"][0]["time"] == "5:00"


def test_the_post_workout_note_sees_the_sets(session, make_user, make_activity):
    activity = _swim(make_activity, make_user())
    facts = workout_facts(session, activity, [])
    assert len([s for s in facts["workout"]["swim"]["sets"] if "interval" in s]) == 4


def test_rests_logged_as_lengths_are_not_swimming(make_user, make_activity):
    detail = _four_by_hundred()
    # How the watch really stores it: a rest between sets as a distance-less length.
    rest = {"seconds": 20.0, "meters": None, "stroke": None, "swolf": None}
    detail["lengths"] = detail["lengths"][:4] + [rest] + detail["lengths"][4:8] + [rest] + detail["lengths"][8:]
    swim = swim_breakdown(_swim(make_activity, make_user(), detail=detail))
    intervals = [s for s in swim["sets"] if "interval" in s]
    assert all(len(i["lengths"]) == 4 for i in intervals)
    assert [h["time"] for h in swim["per_100m"]] == ["1:24", "1:28", "1:30", "1:20"]
