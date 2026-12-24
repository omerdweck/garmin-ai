# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The watch app: pairing, what it reads as web_rw, what it changes through the
worker, and the promise that the wrist and the phone don't repeat each other.
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlmodel import select

from app import tasks
from app.core import clock
from app.core.config import settings
from app.models.calorie_entry import CalorieEntry
from app.models.daily_metric import DailyMetric
from app.models.watch_device import WatchDevice
from app.models.workout import STATUS_PLANNED
from app.services import calorie_tracking, watch, watch_voice
from app.services import workouts as workout_service
from app.services.sync_lock import _redis
from app.services.workout_schema import parse_workout
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401
from tests.workout_examples import EXAMPLES


def _planned(session, user_id, sport="running", status=STATUS_PLANNED):
    workout, _ = parse_workout({**EXAMPLES[sport], "date": clock.today().isoformat()})
    row = workout_service.save_workout(session, user_id, workout)
    row.status = status
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _night(session, user_id, minutes=None, score=None, days_ago=0):
    session.add(DailyMetric(user_id=user_id, date=clock.today() - timedelta(days=days_ago),
                            sleep_duration_minutes=minutes, sleep_score=score))
    session.commit()


@pytest.fixture
def run_now():
    """Runs the queued job at once, as the worker would, and hands its result to the poll."""
    results = {}

    def send_task(name, args=None, task_id=None, **_):
        fn = {
            "app.tasks.watch_action_task": tasks.watch_action_task,
            "app.tasks.watch_voice_task": tasks.watch_voice_task,
        }.get(name)
        if fn is not None:
            results[task_id] = fn(*args)

    class Result:
        def __init__(self, job_id, app=None):
            self.result = results.get(job_id)

        def successful(self):
            return self.result is not None

        def failed(self):
            return False

    with patch("app.routers.chat.celery_app.send_task", side_effect=send_task) as queued, \
         patch("app.routers.chat.AsyncResult", Result), patch("app.routers.watch.HOLD_SECONDS", 0):
        yield queued


@pytest.fixture
def paired(client, admin_db, outbox):
    """(user id, the headers their watch sends)."""
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    started = client.post("/api/watch/pair/start", json={"name": "fenix 7"}).json()
    assert client.post("/api/watch/confirm", json={"code": started["code"]}, headers=CSRF).json() == {"name": "fenix 7"}
    client.cookies.clear()  # from here on, only the watch's own token
    return me, {"Authorization": f"Bearer {started['token']}"}


def test_pairing_from_code_to_first_request(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    started = client.post("/api/watch/pair/start", json={"name": "fenix 7 <b>"}).json()
    ask = {"token": started["token"]}
    assert len(started["code"]) == 6
    assert client.post("/api/watch/pair/state", json=ask).json() == {"state": "pending"}
    auth = {"Authorization": f"Bearer {started['token']}"}
    assert client.get("/api/watch/home", headers=auth).status_code == 401  # the secret alone opens nothing

    assert client.post("/api/watch/confirm", json={"code": started["code"]}, headers=CSRF).status_code == 401
    _login(client)
    assert client.post("/api/watch/confirm", json={"code": started["code"]}).status_code == 403  # no CSRF header
    spaced = started["code"][:3] + " " + started["code"][3:]
    assert client.post("/api/watch/confirm", json={"code": spaced}, headers=CSRF).status_code == 200

    # Asked twice, answered twice: a reply lost on the way must not strand the watch.
    assert client.post("/api/watch/pair/state", json=ask).json() == {"state": "ok"}
    assert client.post("/api/watch/pair/state", json=ask).json() == {"state": "ok"}
    assert client.get("/api/watch/home", headers=auth).status_code == 200
    # A code works once.
    assert client.post("/api/watch/confirm", json={"code": started["code"]}, headers=CSRF).status_code == 400
    row = admin_db.exec(select(WatchDevice)).one()
    assert started["token"] not in row.token_hash and "<" not in row.name


def test_an_unknown_token_is_expired_not_pending(client, admin_db):
    assert client.post("/api/watch/pair/state", json={"token": "x" * 43}).json() == {"state": "expired"}


def test_guessing_codes_is_limited(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    _login(client)
    codes = [client.post("/api/watch/confirm", json={"code": "000000"}, headers=CSRF).status_code for _ in range(12)]
    assert codes[:10] == [400] * 10 and codes[-1] == 429


def test_a_removed_watch_stops_at_once_and_only_by_its_owner(client, admin_db, outbox, paired):
    me, auth = paired
    device = admin_db.exec(select(WatchDevice)).one()
    _member(client, admin_db, outbox, email="eve@example.com")
    _login(client, email="eve@example.com")
    assert client.post(f"/api/watch/devices/{device.id}/remove", headers=CSRF).status_code == 404
    client.cookies.clear()
    _login(client)
    assert [d["name"] for d in client.get("/api/watch/devices").json()["devices"]] == ["fenix 7"]
    assert client.post(f"/api/watch/devices/{device.id}/remove", headers=CSRF).json() == {"devices": []}
    assert client.get("/api/watch/home", headers=auth).status_code == 401


def test_a_watch_token_opens_nothing_but_the_watch(client, paired):
    _, auth = paired
    assert client.get("/api/chat/history", headers=auth).status_code == 401
    assert client.get("/api/watch/devices", headers=auth).status_code == 401


def test_home_is_one_small_answer(client, admin_db, paired):
    me, auth = paired
    calorie_tracking.set_target(admin_db, me, 2000)
    calorie_tracking.add_entry(admin_db, me, 600)
    _night(admin_db, me, minutes=460, score=85)
    row = _planned(admin_db, me)
    response = client.get("/api/watch/home", headers=auth)
    body = response.json()
    assert body["alert"] is None and body["night"] is True
    assert body["cal"]["eaten"] == 600 and body["cal"]["target"] == 2000 and body["cal"]["last"]["kcal"] == 600
    assert body["workout"]["id"] == row.id and body["workout"]["can_ease"] is True
    assert body["voice"] is False
    assert len(response.content) < 1500


def test_home_with_no_data_at_all(client, paired):
    body = client.get("/api/watch/home", headers=paired[1]).json()
    assert body["alert"] is None and body["verdict"] is None and body["cal"] == {"on": False} and body["line"]


def test_morning_waits_for_the_night_then_alerts(client, admin_db, paired):
    me, auth = paired
    with patch("app.routers.watch.app_sync.request_sync", return_value="started") as sync, \
         patch("app.routers.watch.MORNING_HOURS", range(24)):
        assert client.post("/api/watch/morning", headers=auth).json()["wait"] is True
        assert sync.called
    assert watch.alerted_today(admin_db, me) is False

    _night(admin_db, me, minutes=310, score=70)
    _planned(admin_db, me)
    body = client.post("/api/watch/morning", headers=auth).json()
    assert body["wait"] is False
    alert = body["home"]["alert"]
    assert alert["title"] == "לילה קצר, 5:10 שעות" and alert["ease"] is True and alert["why"]
    assert watch.alerted_today(admin_db, me) is True


def test_a_meal_sent_twice_is_logged_once(client, admin_db, paired, run_now):
    me, auth = paired
    calorie_tracking.set_target(admin_db, me, 2000)
    meal = {"kcal": 400, "id": "abc-12345"}
    first = client.post("/api/watch/food", json=meal, headers=auth).json()
    second = client.post("/api/watch/food", json=meal, headers=auth).json()
    assert first["state"] == second["state"] == "done"
    assert first["result"]["entry"] == second["result"]["entry"]
    assert second["cal"]["eaten"] == 400

    undone = client.post("/api/watch/undo", json={"entry": first["result"]["entry"]}, headers=auth).json()
    assert undone["cal"]["eaten"] == 0
    assert client.post("/api/watch/undo", json={"entry": first["result"]["entry"]}, headers=auth).json()["result"]["ok"]


def test_a_meal_kept_offline_lands_on_its_own_day(client, admin_db, paired, run_now):
    me, auth = paired
    calorie_tracking.set_target(admin_db, me, 2000)
    yesterday = clock.today() - timedelta(days=1)
    client.post("/api/watch/food", json={"kcal": 300, "id": "late-0001", "date": yesterday.isoformat()}, headers=auth)
    assert calorie_tracking.consumed_on(admin_db, me, yesterday) == 300
    assert calorie_tracking.consumed_on(admin_db, me) == 0
    old = (clock.today() - timedelta(days=30)).isoformat()
    refused = client.post("/api/watch/food", json={"kcal": 300, "id": "late-0002", "date": old}, headers=auth).json()
    assert refused["result"]["ok"] is False


def test_meals_need_tracking_and_a_sane_number(client, admin_db, paired, run_now):
    me, auth = paired
    assert client.post("/api/watch/food", json={"kcal": 400, "id": "abc-12345"}, headers=auth).json()["result"]["ok"] is False
    assert client.post("/api/watch/food", json={"kcal": 0, "id": "abc-12345"}, headers=auth).status_code == 422
    assert admin_db.exec(select(CalorieEntry)).all() == []


def test_a_question_goes_to_the_coach_as_a_watch_question(client, paired, run_now):
    me, auth = paired
    answer = client.post("/api/watch/ask", json={"text": " מה האימון היום? "}, headers=auth).json()
    assert answer["state"] == "pending"
    assert run_now.call_args.args[0] == "app.tasks.watch_coach_turn_task"
    assert run_now.call_args.kwargs["args"] == [me, "מה האימון היום?"]
    assert client.get(f"/api/watch/job/{answer['job']}", headers=auth).json()["state"] == "pending"


def test_voice_is_off_until_a_service_is_configured(client, paired):
    _, auth = paired
    got = client.post("/api/watch/voice", content=b"RIFF", headers={**auth, "Content-Type": "audio/wav"})
    assert got.status_code == 404


def test_voice_for_food_is_an_offer_not_an_entry(client, admin_db, paired, run_now, monkeypatch):
    me, auth = paired
    monkeypatch.setattr(settings, "transcription_url", "https://stt.example/v1/audio/transcriptions")
    calorie_tracking.set_target(admin_db, me, 2000)
    heard = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"text": "אכלתי חומוס עם פיתה"})
    headers = {**auth, "Content-Type": "audio/ogg"}
    with patch.object(watch_voice.httpx, "post", return_value=heard) as sent, \
         patch.object(watch_voice, "estimate_kcal", return_value=550):
        started = client.post("/api/watch/voice?mode=food", content=b"OggS....", headers=headers).json()
        result = client.get(f"/api/watch/job/{started['job']}", headers=auth).json()["result"]
    assert result == {"ok": True, "text": "אכלתי חומוס עם פיתה", "kcal": 550}
    assert sent.call_args.kwargs["files"]["file"][1] == b"OggS...."
    assert calorie_tracking.consumed_on(admin_db, me) == 0
    assert not list(_redis().scan_iter("watch-voice:*"))  # the recording is gone

    assert client.post("/api/watch/voice", content=b"x", headers={**auth, "Content-Type": "text/plain"}).status_code == 415
    big = b"x" * (watch_voice.MAX_BYTES + 1)
    assert client.post("/api/watch/voice", content=big, headers=headers).status_code == 413


