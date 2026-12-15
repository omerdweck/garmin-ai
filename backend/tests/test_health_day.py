"""
The health tab's day view: reading Garmin's answers (minute data, the day's
totals and the night's sleep), the calendar-day window, the cache that
spares Garmin repeat visits, and the route that answers from the cache or
hands the fetch to the worker.
"""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.core import clock
from app.core.garmin_client import GarminRateLimitError
from app.core.security import create_miniapp_token
from app.db.session import get_session
from app.models.garmin_account import GarminAccount
from app.services import garmin_throttle, health_day
from app.services.sync_lock import _redis
from app.webapp import app

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)  # 14:00 in Israel
MIN = 60 * 1000


def _ms(moment):
    return int(moment.timestamp() * 1000)


def _garmin_day(day: date, bpm=60, stress=30, battery=80):
    """Garmin's three answers for a day, a reading every 30 minutes."""
    start = datetime(day.year, day.month, day.day, tzinfo=clock.LOCAL_TZ)
    stamps = [_ms(start + timedelta(minutes=30 * i)) for i in range(48)]
    heart = {
        "restingHeartRate": 52,
        "heartRateValueDescriptors": [{"key": "timestamp", "index": 0}, {"key": "heartrate", "index": 1}],
        "heartRateValues": [[t, bpm] for t in stamps] + [[stamps[-1] + MIN, None]],
    }
    stress_payload = {
        "stressValueDescriptorsDTOList": [{"key": "timestamp", "index": 0}, {"key": "stressLevel", "index": 1}],
        "stressValuesArray": [[t, stress] for t in stamps] + [[stamps[0] + MIN, -1]],
        "bodyBatteryValueDescriptorsDTOList": [
            {"key": "timestamp", "index": 0}, {"key": "bodyBatteryStatus", "index": 1},
            {"key": "bodyBatteryLevel", "index": 2}, {"key": "bodyBatteryVersion", "index": 3},
        ],
        "bodyBatteryValuesArray": [[t, "MEASURED", battery - i % 2 * 5, 2.0] for i, t in enumerate(stamps)],
    }
    utc0 = start.astimezone(timezone.utc)
    steps = [
        {"startGMT": (utc0 + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%S.0"), "endGMT": "", "steps": 100}
        for i in range(96)
    ]
    return heart, stress_payload, steps


def _totals(day: date):
    return {
        "totalSteps": 9876, "dailyStepGoal": 8000, "totalDistanceMeters": 7400.0,
        "totalKilocalories": 2500, "activeKilocalories": 600, "floorsAscended": 7.0,
        "moderateIntensityMinutes": 20, "vigorousIntensityMinutes": 15,
        "restingHeartRate": 51, "minHeartRate": 45, "maxHeartRate": 162,
        "averageStressLevel": 28, "bodyBatteryHighestValue": 90, "bodyBatteryLowestValue": 20,
    }


def _night(day: date):
    bed = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(hours=1, minutes=30)  # 22:30 "local"
    return {
        "dailySleepDTO": {
            "sleepTimeSeconds": 7 * 3600, "deepSleepSeconds": 5400, "lightSleepSeconds": 12600,
            "remSleepSeconds": 7200, "awakeSleepSeconds": 1200,
            "sleepStartTimestampLocal": int(bed.timestamp() * 1000),
            "sleepEndTimestampLocal": int((bed + timedelta(hours=7, minutes=20)).timestamp() * 1000),
            "sleepScores": {"overall": {"value": 81, "qualifierKey": "GOOD"}},
        },
    }


@pytest.fixture(autouse=True)
def clean_cache():
    for key in _redis().scan_iter("health-day:*"):
        _redis().delete(key)
    for key in _redis().scan_iter("ratelimit:health-day:*"):
        _redis().delete(key)
    _redis().delete(garmin_throttle.KEY)
    yield


@pytest.fixture
def garmin():
    """A Garmin that answers per date and counts the calls."""
    calls = []

    def answer(kind):
        def call(_session, iso):
            calls.append((kind, iso))
            day = date.fromisoformat(iso)
            if kind == "totals":
                return _totals(day)
            if kind == "sleep":
                return _night(day)
            return _garmin_day(day)[["hr", "stress", "steps"].index(kind)]
        return call

    with patch("app.services.health_day.resume_garmin_session", return_value=object()), \
         patch("app.services.health_day.decrypt", return_value="token"), \
         patch("app.services.health_day.get_day_heart_rate", side_effect=answer("hr")), \
         patch("app.services.health_day.get_day_stress", side_effect=answer("stress")), \
         patch("app.services.health_day.get_day_steps", side_effect=answer("steps")), \
         patch("app.services.health_day.get_day_totals", side_effect=answer("totals")), \
         patch("app.services.health_day.get_day_sleep", side_effect=answer("sleep")):
        yield calls


def test_the_window_is_a_calendar_day():
    start, end, day = health_day.window(0, NOW)
    assert day == date(2026, 12, 15) and end - start == 24 * 60 * MIN
    assert datetime.fromtimestamp(start / 1000, clock.LOCAL_TZ).hour == 0
    assert health_day.window(2, NOW)[2] == date(2026, 12, 13)
    # Just after midnight in Israel it's already the next day, though not in UTC.
    late = datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc)
    assert health_day.window(0, late)[2] == date(2026, 12, 16)


def test_garmins_answers_are_read_by_their_descriptors():
    parsed = health_day.parse_day(*_garmin_day(date(2026, 12, 14)))
    assert len(parsed["hr"]) == 48  # the None reading dropped
    assert len(parsed["stress"]) == 48  # "not measurable" (-1) dropped
    assert {v for _, v in parsed["battery"]} == {80, 75}
    assert len(parsed["steps"]) == 96 and parsed["resting"] == 52
    # Columns are found by name, not position.
    heart, stress, steps = _garmin_day(date(2026, 12, 14))
    heart["heartRateValueDescriptors"] = [{"key": "heartrate", "index": 0}, {"key": "timestamp", "index": 1}]
    heart["heartRateValues"] = [[v, t] for t, v in heart["heartRateValues"]]
    assert health_day.parse_day(heart, stress, steps)["hr"] == parsed["hr"]


def test_garbage_from_garmin_is_skipped_not_fatal():
    parsed = health_day.parse_day({"heartRateValues": [["x", 1], [1], None]}, None, [{"startGMT": "bad"}, "?"])
    assert parsed["hr"] == parsed["stress"] == parsed["battery"] == parsed["steps"] == []
    assert parsed["resting"] is None and parsed["sleep"] is None
    assert set(parsed["summary"].values()) == {None}


def test_a_day_has_its_totals_its_night_and_its_curves(session, make_user, garmin):
    user = make_user()
    view = health_day.load(session, user.id, 0, NOW)
    assert sorted({iso for _, iso in garmin}) == ["2026-12-15"]
    assert {kind for kind, _ in garmin} == {"hr", "stress", "steps", "totals", "sleep"}
    s = view["summary"]
    assert s["steps"] == 9876 and s["step_goal"] == 8000 and s["calories"] == 2500
    assert s["intensity_minutes"] == 20 + 2 * 15
    assert s["avg_hr"] == 60 and s["resting_hr"] == 51 and s["max_hr"] == 162
    assert s["avg_stress"] == 28 and s["battery_high"] == 90
    assert s["battery_charged"] > 0 and s["battery_drained"] > 0
    night = view["sleep"]
    assert night["minutes"] == 420 and night["deep"] == 90 and night["score"] == 81
    assert night["bed"] == "22:30" and night["wake"] == "05:50"
    assert len(view["hr"]) == 48 and view["start"] <= view["hr"][0][0] < view["hr"][-1][0] < view["end"]
    assert view["last_reading_at"] is not None and view["empty"] is False


def test_a_day_without_a_night_or_totals_still_shows(session, make_user, garmin):
    user = make_user()
    with patch("app.services.health_day.get_day_sleep", return_value={}), \
         patch("app.services.health_day.get_day_totals", return_value={}):
        view = health_day.load(session, user.id, 1, NOW)
    assert view["sleep"] is None
    assert view["summary"]["steps"] == 96 * 100  # falls back to the step buckets
    assert view["summary"]["max_hr"] == 60


def test_a_cached_day_costs_garmin_nothing(session, make_user, garmin):
    user = make_user()
    health_day.load(session, user.id, 0, NOW)
    first = len(garmin)
    assert health_day.from_cache(user.id, 0, NOW) is not None
    health_day.load(session, user.id, 0, NOW)
    assert len(garmin) == first
    health_day.load(session, user.id, 1, NOW)  # another day is its own fetch
    assert len(garmin) == 2 * first


def test_someone_elses_cache_is_not_shared(session, make_user, garmin):
    me, other = make_user(), make_user()
    health_day.load(session, me.id, 0, NOW)
    assert health_day.from_cache(other.id, 0, NOW) is None


def test_no_garmin_no_paused_account_no_calls(session, make_user, garmin):
    user = make_user()
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()
    account.disconnected_at = NOW
    session.add(account)
    session.commit()
    with pytest.raises(health_day.HealthDayError):
        health_day.load(session, user.id, 0, NOW)
    assert garmin == []


def test_throttling_backs_everyone_off(session, make_user):
    user = make_user()
    with patch("app.services.health_day.resume_garmin_session", side_effect=GarminRateLimitError("429")), \
         patch("app.services.health_day.decrypt", return_value="token"):
        with pytest.raises(health_day.HealthDayError, match="עמוס"):
            health_day.load(session, user.id, 0, NOW)
    assert garmin_throttle.is_throttled()
    with patch("app.services.health_day.resume_garmin_session") as resume:
        with pytest.raises(health_day.HealthDayError):
            health_day.load(session, make_user().id, 0, NOW)
        resume.assert_not_called()


# --- the route -------------------------------------------------------------------


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app)
    app.dependency_overrides.clear()


def _headers(user):
    return {"Authorization": f"Bearer {create_miniapp_token(user.id)}"}


def test_the_route_answers_from_cache_or_starts_a_job(client, session, make_user, garmin):
    user = make_user()
    with patch("app.routers.chat.celery_app.send_task") as send:
        started = client.get("/api/health-day?offset=0", headers=_headers(user))
    assert started.status_code == 200 and "job" in started.json()
    assert send.call_args.args[0] == "app.tasks.health_day_task" and send.call_args.kwargs["args"] == [user.id, 0]

    health_day.load(session, user.id, 0)  # what the worker does
    ready = client.get("/api/health-day?offset=0", headers=_headers(user)).json()
    assert ready["day"]["hr"] and ready["day"]["summary"]["steps"]


def test_the_route_refuses_far_days_and_strangers(client, make_user):
    user = make_user()
    assert client.get(f"/api/health-day?offset={health_day.MAX_OFFSET + 1}", headers=_headers(user)).status_code == 422
    assert client.get("/api/health-day?offset=0").status_code == 401


def test_sync_now_drops_todays_copy(client, session, make_user, garmin):
    user = make_user()
    health_day.load(session, user.id, 0)
    assert _redis().exists(health_day._key(user.id, clock.today()))
    with patch("app.services.app_sync.request_sync", return_value="queued"):
        client.post("/api/sync", headers=_headers(user))
    assert not _redis().exists(health_day._key(user.id, clock.today()))
