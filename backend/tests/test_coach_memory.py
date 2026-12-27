"""What the coach knows before the athlete says a word - and what it must not know."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.core import claude_client, clock
from app.core.claude_client import _execute_tool
from app.models.daily_metric import DailyMetric
from app.models.notification import KIND_DAILY_SUMMARY, KIND_RECORD, KIND_WEEKLY_REPORT, Notification
from app.services import account_lifecycle, coach_memory, workout_log, workouts
from app.services.workout_schema import parse_workout

SUN = date(2026, 12, 20)
MON, TUE, WED, THU, FRI = (SUN + timedelta(days=n) for n in (1, 2, 3, 4, 5))
SECRET = "OTHER-USERS-SECRET"


@pytest.fixture(autouse=True)
def now():
    with patch("app.core.clock._now_utc") as moment:
        moment.return_value = datetime(2026, 12, 20, 5, tzinfo=timezone.utc)
        yield moment


@pytest.fixture
def me(make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(workout_log.settings, "admin_chat_id", user.telegram_chat_id)
    return user


def run(name, day, km=5):
    workout, errors = parse_workout({"sport": "running", "name": name, "date": day.isoformat(), "steps": [
        {"kind": "interval", "end": "distance", "meters": km * 1000, "target": {"type": "pace", "low": 350, "high": 380}}]})
    assert not errors
    return workout


@pytest.fixture
def told(session):
    def _told(user, kind, text, days_ago):
        session.add(Notification(user_id=user.id, kind=kind, text=text, source_key=f"{kind}:{text}",
                                 created_at=clock.now_utc() - timedelta(days=days_ago)))
        session.commit()
    return _told


def memory(session, user):
    text = coach_memory.memory_block(session, user.id)
    return json.loads(text[text.index("{"):])


def test_nothing_for_an_athlete_it_is_not_open_to(session, me, make_user, make_activity):
    other = make_user()
    make_activity(other)
    assert coach_memory.memory_block(session, other.id) is None


def test_the_last_summaries_are_remembered_oldest_first(session, me, told):
    for n in range(5):
        told(me, KIND_DAILY_SUMMARY, f"daily-{n}", days_ago=n)
        told(me, KIND_WEEKLY_REPORT, f"weekly-{n}", days_ago=n * 7)
    told(me, KIND_RECORD, "a record", days_ago=0)
    sent = memory(session, me)["summaries_you_sent"]
    assert [s["text"] for s in sent["daily"]] == ["daily-2", "daily-1", "daily-0"]
    assert [s["text"] for s in sent["weekly"]] == ["weekly-1", "weekly-0"]
    assert sent["daily"][-1]["on"] == "2026-12-20"


def test_performed_workouts_show_plan_next_to_what_was_done(session, me, make_activity):
    row = workouts.save_workout(session, me.id, run("Easy", SUN))
    row.created_at = clock.now_utc()
    workouts.plan_workout(session, me.id, row.id, SUN)
    planned = make_activity(me, garmin_activity_id=1, distance_meters=6000, start_time=datetime(2026, 12, 20, 9), raw_json={})
    extra = make_activity(me, garmin_activity_id=2, activity_type="yoga", distance_meters=None,
                          start_time=datetime(2026, 12, 20, 19), raw_json={})
    for a in (planned, extra):
        workout_log.evaluate(session, a)
    done = memory(session, me)["performed"]
    assert [d["type"] for d in done] == ["running", "yoga"]
    assert done[0]["km"] == 6 and done[0]["against_plan"]["proposed"]["km"] == 5
    assert done[1]["against_plan"] == "extra"


def test_only_ten_workouts_and_the_newest_ones(session, me, make_activity):
    for n in range(12):
        make_activity(me, activity_name=f"run-{n}", start_time=datetime(2026, 12, 19, 8) - timedelta(days=n))
    names = [d["name"] for d in memory(session, me)["performed"]]
    assert names == [f"run-{n}" for n in range(9, -1, -1)]


def test_a_week_approved_in_part_shows_only_that_part(session, me):
    _, rows = workouts.save_week(session, me.id, [run("One", MON), run("Two", TUE), run("Three", WED)])
    workouts.plan_workout(session, me.id, rows[0].id, MON)
    workouts.discard_draft(session, me.id, rows[1].id)
    found = memory(session, me)
    assert [w["name"] for w in found["next_approved"]] == ["One"]
    assert found["next_approved"][0]["origin"] == ["as_proposed"]
    text = json.dumps(found)
    assert "Two" not in text and "Three" not in text
    # Of a rejected proposal, only that it was rejected.
    assert found["proposals_rejected_lately"] == [{"on": "2026-12-20", "workouts": 1}]


def test_the_next_three_only(session, me):
    for name, day in (("A", MON), ("B", TUE), ("C", WED), ("D", THU)):
        row = workouts.save_workout(session, me.id, run(name, day))
        workouts.plan_workout(session, me.id, row.id, day)
    assert [w["name"] for w in memory(session, me)["next_approved"]] == ["A", "B", "C"]


@pytest.mark.parametrize("via", ["bot", "web"])
def test_a_manual_change_is_known_whatever_made_it(session, me, via):
    row = workouts.save_workout(session, me.id, run("Easy", MON))
    workouts.plan_workout(session, me.id, row.id, MON)
    workouts.plan_workout(session, me.id, row.id, WED, via=via)
    found = memory(session, me)
    assert found["changes_last_14_days"][0]["by"] == "user"
    assert found["changes_last_14_days"][0]["changed"] == [{"what": "date", "from": "2026-12-21", "to": "2026-12-23"}]
    assert found["next_approved"][0]["origin"] == ["changed_by_athlete"]


def test_goal_and_fitness_with_what_changed(session, me, make_activity):
    me.training_goal = "10K in 50 minutes"
    session.add(me)
    for days_ago, vo2, ten_k in ((30, 46.0, 3260), (1, 47.0, 3170)):
        session.add(DailyMetric(user_id=me.id, date=SUN - timedelta(days=days_ago), vo2_max=vo2, race_predict_10k_seconds=ten_k))
    session.commit()
    make_activity(me, start_time=datetime(2026, 12, 1, 8), raw_json={"activityTrainingLoad": 100})
    found = memory(session, me)
    assert found["goal"]["text"] == "10K in 50 minutes"
    assert found["fitness"]["vo2_max"] == {"now": 47.0, "four_weeks_ago": 46.0}
    assert found["fitness"]["race_estimate_10k_seconds"] == {"now": 3170, "four_weeks_ago": 3260}
    assert found["fitness"]["fitness"]["now"] > 0


def test_nothing_of_another_athlete(session, me, make_user, make_activity, told):
    other = make_user(training_goal=SECRET)
    make_activity(other, activity_name=SECRET, start_time=datetime(2026, 12, 19, 8))
    told(other, KIND_DAILY_SUMMARY, SECRET, 0)
    row = workouts.save_workout(session, other.id, run(SECRET, MON))
    workouts.plan_workout(session, other.id, row.id, MON)
    workouts.plan_workout(session, other.id, row.id, TUE)
    workouts.save_workout(session, other.id, run(SECRET, WED))
    assert SECRET not in (coach_memory.memory_block(session, me.id) or "")
    assert SECRET not in _execute_tool(session, me, "get_waiting_proposals", {})


def test_a_waiting_proposal_is_out_of_memory_but_can_be_opened(session, me):
    _, rows = workouts.save_week(session, me.id, [run("Waiting", MON)])
    assert "Waiting" not in (coach_memory.memory_block(session, me.id) or "")
    opened = json.loads(_execute_tool(session, me, "get_waiting_proposals", {}))
    assert opened["status"] == "not_approved"
    assert opened["workouts"][0]["workout_id"] == rows[0].id
    assert opened["workouts"][0]["spec"]["steps"]


def _turn(session, user):
    answer = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="ok")])
    with patch.object(claude_client, "_client"), patch.object(claude_client, "_call_claude", return_value=answer) as call:
        claude_client.chat_with_coach(session, user, "hi")
    return call.call_args.kwargs["system"]


def test_memory_reaches_the_coach_after_the_cached_part(session, me, make_activity):
    make_activity(me, activity_name="Morning run", start_time=datetime(2026, 12, 19, 8))
    fixed, volatile = _turn(session, me)
    assert fixed["cache_control"] and "Morning run" not in fixed["text"]
    # Its own cache point, so a change here never costs the fixed part's cache.
    assert "Morning run" in volatile["text"] and volatile["cache_control"]


def test_an_athlete_without_memory_is_sent_what_they_always_were(session, me, make_user, make_activity):
    other = make_user()
    make_activity(other, activity_name="Morning run")
    _, volatile = _turn(session, other)
    assert "Morning run" not in volatile["text"] and "cache_control" not in volatile


def test_a_failure_in_memory_does_not_silence_the_coach(session, me):
    with patch.object(coach_memory, "_performed", side_effect=RuntimeError):
        assert _turn(session, me)


def test_deleting_the_account_leaves_nothing_to_remember(session, me, told, make_activity):
    told(me, KIND_DAILY_SUMMARY, "x", 0)
    make_activity(me)
    account_lifecycle.delete_user_completely(session, me.id)
    assert coach_memory.memory_block(session, me.id) is None
