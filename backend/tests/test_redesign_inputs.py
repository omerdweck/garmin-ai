# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
What the redesigned app reads: gender (Garmin's value and the correction),
the goal race, the muscle summary, the night's timeline and 14-day trends.
"""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core import clock
from app.models.daily_metric import DailyMetric
from app.services import dashboard_stats, gender, goal_race, health_day, muscles, readiness, web_planner
from app.services.garmin_sync import _sync_gender
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401

TODAY = date(2026, 12, 23)


# --- gender --------------------------------------------------------------------


@pytest.mark.parametrize("profile, stored", [
    ({"userData": {"gender": "MALE"}}, "male"),
    ({"userData": {"gender": "FEMALE"}}, "female"),
    ({"userData": {"gender": None}}, "unspecified"),
    ({"userData": {"gender": 7}}, "unspecified"),
    ({"userData": None}, "unspecified"),
    ({}, "unspecified"),
    (None, "unspecified"),
])
def test_garmins_answer_is_read_without_guessing(profile, stored):
    assert gender.from_garmin(profile) == stored


def test_the_members_choice_beats_garmin():
    assert gender.effective("male", None) == "male"
    assert gender.effective("male", "female") == "female"
    assert gender.effective("male", "none") is None
    assert gender.effective("unspecified", None) is None
    assert gender.effective(None, None) is None


def test_every_sentence_has_all_three_forms():
    texts = [title for _, title, _ in readiness.VERDICTS.values()]
    for text in texts:
        for who in ("male", "female", None):
            shown = gender.word(text, who)
            assert shown.strip() and not set("{|}") & set(shown)
    title = readiness.VERDICTS["push"][1]
    assert len({gender.word(title, w) for w in ("male", "female", None)}) == 3


def test_the_sync_asks_garmin_once(session, make_user):
    user = make_user()
    with patch("app.services.garmin_sync.get_profile_settings", return_value={"userData": {"gender": "FEMALE"}}) as ask:
        _sync_gender(session, user.id, object())
        _sync_gender(session, user.id, object())
    assert ask.call_count == 1
    assert gender.of(session, user.id) == "female"


def test_the_website_corrects_and_resets_it(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    assert client.get("/api/web/me").json()["gender"] is None
    assert client.put("/api/settings", json={"gender_choice": "female"}, headers=CSRF).json()["gender_choice"] == "female"
    assert client.get("/api/web/me").json()["gender"] == "female"
    assert client.put("/api/settings", json={"gender_choice": None}, headers=CSRF).json()["gender_choice"] is None
    assert client.put("/api/settings", json={"gender_choice": "x"}, headers=CSRF).status_code == 422


def test_the_bot_corrects_it(session, make_user):
    from app.bot import preferences

    user = make_user(gender_garmin="male")
    query = SimpleNamespace(
        data="gender:set:female", answer=AsyncMock(), edit_message_text=AsyncMock(),
        message=SimpleNamespace(chat_id=user.telegram_chat_id, reply_text=AsyncMock()),
    )

    def press(data):
        query.data = data
        asyncio.run(preferences.on_gender_setting(SimpleNamespace(callback_query=query), SimpleNamespace(user_data={})))
        session.refresh(user)

    press("gender:set:female")
    assert user.gender_choice == "female"
    press("gender:set:forged")
    assert user.gender_choice == "female"
    press("gender:set:auto")
    assert user.gender_choice is None and gender.of(session, user.id) == "male"


# --- the goal race ---------------------------------------------------------------


def test_a_race_is_saved_replaced_and_deleted_by_the_worker(session, make_user):
    user = make_user()
    day = (clock.today() + timedelta(days=60)).isoformat()
    act = lambda action, **p: web_planner.act(session, user.id, action, p)  # noqa: E731
    assert act("race_save", name=" מרתון  תל אביב ", date=day, distance_m=42195, target_seconds=14400)["ok"]
    assert act("race_save", name="חצי", date=day, distance_m=21097)["ok"]
    race = goal_race.get(session, user.id)
    assert (race.name, race.distance_m, race.target_seconds) == ("חצי", 21097, None)
    assert act("race_delete")["ok"] and goal_race.get(session, user.id) is None
    assert not act("race_delete")["ok"]


@pytest.mark.parametrize("bad", [
    {"name": "  "}, {"day": "2026-13-40"}, {"day": "2026-12-22"}, {"day": "2030-01-01"},
    {"distance_m": 5}, {"distance_m": None}, {"target_seconds": 3},
])
def test_a_bad_race_is_refused(session, make_user, bad):
    good = {"name": "מרוץ", "day": "2027-02-26", "distance_m": 10000, "target_seconds": 3000}
    with pytest.raises(goal_race.GoalRaceError):
        goal_race.save(session, make_user().id, TODAY, **{**good, **bad})


def test_the_countdown_and_the_gap(session, make_user):
    user = make_user()
    session.add(DailyMetric(user_id=user.id, date=TODAY, race_predict_10k_seconds=3120))
    session.commit()
    goal_race.save(session, user.id, TODAY, name="מרוץ", day="2027-01-02", distance_m=10000, target_seconds=3000)
    race = dashboard_stats.goals(session, user.id, TODAY)["goal_race"]
    assert (race["days_left"], race["predicted_seconds"], race["gap_seconds"]) == (10, 3120, 120)
    # A distance Garmin doesn't predict gets no invented number.
    goal_race.save(session, user.id, TODAY, name="מרוץ", day="2027-01-02", distance_m=15000, target_seconds=5000)
    race = dashboard_stats.goals(session, user.id, TODAY)["goal_race"]
    assert race["predicted_seconds"] is None and race["gap_seconds"] is None


# --- muscles ----------------------------------------------------------------------


def _set(category, reps=10, kind="ACTIVE"):
    return {"setType": kind, "repetitionCount": reps, "exercises": [
        {"category": "UNKNOWN", "probability": 99}, {"category": category, "probability": 60},
    ]}


SETS = {"exerciseSets": [
    _set("BENCH_PRESS"), _set("BENCH_PRESS", 8), _set("SQUAT"), _set(None), _set("ROW", kind="REST"),
]}


def test_sets_are_counted_per_muscle():
    got = muscles.summarize([SETS, None])
    assert got["sets"] == 4 and got["unknown_sets"] == 1
    assert got["muscles"][0] == {"muscle": "חזה", "sets": 2, "reps": 18}
    assert got["exercises"][0] == {"exercise": "Bench Press", "muscle": "חזה", "sets": 2, "reps": 18}


def test_the_window_counts_only_this_member_and_these_days(session, make_user, make_activity):
    me, other = make_user(), make_user()
    now = datetime(2026, 12, 20, 8)
    make_activity(me, activity_type="strength_training", start_time=now, exercise_sets=SETS)
    make_activity(me, activity_type="strength_training", start_time=now)  # sets not fetched yet
    make_activity(me, activity_type="strength_training", start_time=now - timedelta(days=60), exercise_sets=SETS)
    make_activity(other, activity_type="strength_training", start_time=now, exercise_sets=SETS)
    got = muscles.window(session, me.id, TODAY, 30)
    assert (got["workouts"], got["workouts_with_sets"], got["sets"]) == (2, 1, 4)


# --- the night, and the trends ------------------------------------------------------


def test_the_nights_timeline_is_in_order_and_skips_garbage():
    level = lambda a, b, code: {"startGMT": f"2026-12-22T{a}:00.0", "endGMT": f"2026-12-22T{b}:00.0", "activityLevel": code}  # noqa: E731
    night = {"avgOvernightHrv": 61, "dailySleepDTO": {"sleepTimeSeconds": 3600, "averageRespirationValue": 13.5}, "sleepLevels": [
        level("22:30", "23:00", 0.0), level("22:00", "22:30", 1.0), level("23:10", "23:00", 2.0),
        level("23:00", "23:20", 9.0), {"startGMT": None}, "x",
    ]}
    got = health_day._sleep(night)
    assert [s[2] for s in got["timeline"]] == ["light", "deep"]
    assert got["hrv"] == 61 and got["respiration"] == 13.5
    del night["sleepLevels"]
    assert health_day._sleep(night)["timeline"] == []


def test_trends_keep_gaps_and_old_values_do_not_become_todays(session, make_user):
    user = make_user()
    session.add(DailyMetric(user_id=user.id, date=TODAY - timedelta(days=10), avg_hrv=55))
    session.commit()
    ring = next(r for r in dashboard_stats.today(session, user.id, TODAY)["rings"] if r["key"] == "hrv")
    assert ring["value"] is None
    assert len(ring["trend"]) == 14 and ring["trend"][-1] == [TODAY.isoformat(), None]
    assert [v for _, v in ring["trend"] if v is not None] == [55]
