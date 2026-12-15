"""
The health tab's day view: reading Garmin's minute-by-minute answers, the
24-hour window, the cache that spares Garmin repeat visits, and the route
that answers from the cache or hands the fetch to the worker.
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
            return _garmin_day(date.fromisoformat(iso))[["hr", "stress", "steps"].index(kind)]
        return call

    with patch("app.services.health_day.resume_garmin_session", return_value=object()), \
         patch("app.services.health_day.decrypt", return_value="token"), \
         patch("app.services.health_day.get_day_heart_rate", side_effect=answer("hr")), \
         patch("app.services.health_day.get_day_stress", side_effect=answer("stress")), \
         patch("app.services.health_day.get_day_steps", side_effect=answer("steps")):
        yield calls


def test_the_window_is_the_last_24_hours_or_a_whole_day():
    start, end, days = health_day.window(0, NOW)
    assert end - start == 24 * 60 * MIN and end == _ms(NOW)
    assert days == [date(2026, 12, 14), date(2026, 12, 15)]
    start, end, days = health_day.window(2, NOW)
    assert days == [date(2026, 12, 13)]
    assert datetime.fromtimestamp(start / 1000, clock.LOCAL_TZ).hour == 0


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
    assert parsed == {"hr": [], "stress": [], "battery": [], "steps": [], "resting": None}


def test_the_last_24_hours_cover_two_days_and_add_up(session, make_user, garmin):
    user = make_user()
    view = health_day.load(session, user.id, 0, NOW)
    assert sorted({iso for _, iso in garmin}) == ["2026-12-14", "2026-12-15"]
    assert view["start"] <= view["hr"]["points"][0][0] and view["hr"]["points"][-1][0] < view["end"]
    assert len(view["hr"]["points"]) == 48  # one every 30 minutes for 24 hours
    assert view["hr"]["min"] == view["hr"]["max"] == 60 and view["hr"]["resting"] == 52
    assert view["stress"]["avg"] == 30
    assert view["battery"]["high"] == 80 and view["battery"]["low"] == 75
    assert view["battery"]["charged"] > 0 and view["battery"]["drained"] > 0
    assert view["steps"]["total"] == 96 * 100
    assert view["empty"] is False


def test_a_cached_day_costs_garmin_nothing(session, make_user, garmin):
    user = make_user()
    health_day.load(session, user.id, 0, NOW)
    first = len(garmin)
    assert health_day.from_cache(user.id, 0, NOW) is not None
    health_day.load(session, user.id, 1, NOW)  # yesterday: already cached as part of the 24 hours
    assert len(garmin) == first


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
    assert ready["day"]["hr"]["points"]


def test_the_route_refuses_far_days_and_strangers(client, make_user):
    user = make_user()
    assert client.get(f"/api/health-day?offset={health_day.MAX_OFFSET + 1}", headers=_headers(user)).status_code == 422
    assert client.get("/api/health-day?offset=0").status_code == 401


def test_sync_now_drops_todays_copy(client, session, make_user, garmin):
    user = make_user()
    health_day.load(session, user.id, 0)
    assert _redis().exists(f"health-day:{user.id}:{clock.today().isoformat()}")
    with patch("app.services.app_sync.request_sync", return_value="queued"):
        client.post("/api/sync", headers=_headers(user))
    assert not _redis().exists(f"health-day:{user.id}:{clock.today().isoformat()}")
