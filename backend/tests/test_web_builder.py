# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""The workout builder and workout files on the website, over HTTP as web_rw."""
from datetime import timedelta
from unittest.mock import patch

from app.core import clock
from app.services import workout_builder
from tests.test_web_planner import _kept_cycling
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401


def _logged_in(client, admin_db, outbox):
    user_id = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    return user_id


def _coach_calls(outbox):
    return [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == "app.tasks.web_coach_turn_task"]


def test_the_choices_match_the_bot(client, admin_db, outbox):
    assert client.get("/api/chat/builder").status_code == 401
    _logged_in(client, admin_db, outbox)
    options = client.get("/api/chat/builder").json()
    assert [s["key"] for s in options["sports"]] == workout_builder.BUILDER_SPORTS
    run = next(s for s in options["sports"] if s["key"] == "running")
    assert run["distance"] == {"min": 1000, "max": 50000}
    assert next(s for s in options["sports"] if s["key"] == "yoga")["distance"] is None
    assert options["days"][0]["date"] == clock.today().isoformat()


def test_a_build_asks_the_coach_in_plain_words(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    day = (clock.today() + timedelta(days=2)).isoformat()
    body = {"sport": "running", "mode": "d", "amount": 8000, "focus": "tempo", "day": day}
    assert client.post("/api/chat/build", json=body, headers=CSRF).status_code == 200
    [[user_id, text]] = _coach_calls(outbox)
    assert user_id == me
    assert "8 ק\"מ" in text and "טמפו" in text and f"date={day}" in text and "build_workout" in text


def test_a_bad_build_is_refused_before_the_coach(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    bad = [
        {"sport": "running", "mode": "t", "amount": 45, "focus": "sweetspot"},   # cycling focus
        {"sport": "yoga", "mode": "d", "amount": 5000, "focus": "general"},     # no distance for yoga
        {"sport": "running", "mode": "t", "amount": 900, "focus": "easy"},      # 15 hours
        {"sport": "running", "mode": "t", "amount": 45, "focus": "easy", "day": "2000-01-01"},
        {"sport": "rocket", "mode": "t", "amount": 45, "focus": "easy"},
    ]
    for body in bad:
        assert client.post("/api/chat/build", json=body, headers=CSRF).status_code == 400, body
    ok = {"sport": "running", "mode": "t", "amount": 45, "focus": "easy"}
    assert client.post("/api/chat/build", json=ok).status_code == 403  # no same-site header
    assert _coach_calls(outbox) == []


def test_the_week_lists_each_workouts_files(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    ride = _kept_cycling(admin_db, me)
    with patch("app.services.workouts.can_send_to_watch", return_value=True):
        day = next(d for d in client.get("/api/schedule").json()["days"] if d["is_today"])
    files = next(p for p in day["planned"] if p["id"] == ride.id)["files"]
    assert files[0] == "fit" and "zwo" in files
