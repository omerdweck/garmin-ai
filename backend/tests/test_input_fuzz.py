"""
Every parameter of every route the internet can reach, given bad values.

The rule: whatever arrives, the answer is an answer - never a 500. A 500 is
a bug an attacker can press repeatedly, a page of traceback in the log, and
for the member a form that "just doesn't work".

Systematic rather than a list of cases. REQUESTS holds one ordinary request
per route; every value inside it (body fields at any depth, query and path
parameters) is replaced in turn by everything in BAD_VALUES. A route without
a row here fails test_every_route_has_a_row, so a new form can't be
forgotten.

What the website queues is then run the way the worker would run it, on the
same bad values: a job that crashes is the same bug one process further on.
"""

import copy
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from kombu.utils.json import dumps as celery_dumps

from app import tasks
from app.core import clock
from app.core.clean_input import require_clean_input
from app.core.config import settings
from app.core.garmin_client import GarminAuthError
from app.core.security import create_miniapp_token, hash_password
from app.core.web_cookies import CSRF_HEADER, CSRF_VALUE
from app.models.athlete_profile import CoachNote
from app.models.calorie_entry import CalorieEntry
from app.models.feedback import Feedback
from app.models.user import User
from app.models.workout import STATUS_PLANNED
from app.services import widget
from app.services import workouts as workout_service
from app.services.workout_schema import parse_workout
from app.webapp import app
from tests.test_web_auth_api import admin_db, client, migrated, outbox  # noqa: F401
from tests.workout_examples import EXAMPLES


def _nested(depth: int):
    value = "x"
    for _ in range(depth):
        value = [value]
    return value


BAD_VALUES = [
    None, True, "", "   ", "a" * 5_000, "א" * 5_000, "😀", "שלום עולם",
    "\x00", "abc\x00def@example.com", "\x01\x1b[31m\x7f", "\u202eabc\u2066", "\ud800",
    "line\r\nBcc: someone@example.com", "' OR 1=1 --", "<img src=x onerror=alert(1)>",
    -1, 0, 1, 2**31, 2**63, 10**30, -(10**30), 1.5, 1e308,
    float("nan"), float("inf"), float("-inf"), "NaN", "123",
    "2026-02-30", "0001-01-01", "9999-12-31", "2026-13-01T99:99",
    "https://fcm.googleapis.com:99999/x", "https://[::1/x",
    [], {}, [None], [2**63], ["\x00"], {"\x00": 1}, _nested(60),
]
# The same idea for what travels in the address.
BAD_IN_URL = ["", "abc", "-1", "0", "2147483648", "9223372036854775808", "1" + "0" * 40, "1.5", "nan",
              "%00", "a%00b", "%ED%A0%80", "%FF", "%F0%9F%98%80", "a" * 3000, "2026-02-30", "%27%20OR%201%3D1"]
# Whole bodies that are not the JSON object the route expects.
RAW_BODIES = [
    b"", b"null", b"[]", b"1", b'"x"', b"{", b"\xff\xfe", b'{"a": NaN}', b"NaN", b'{"text": "\\ud800"}',
    b"[" * 100_000, b'{"a":' * 5_000 + b"1" + b"}" * 5_000, b'{"a": ' + b"9" * 5_000 + b"}",
]

EMAIL, PASSWORD = "dana@example.com", "correct horse battery"
SPEC = EXAMPLES["running"]
CREDENTIAL = {"id": "AAAA", "rawId": "AAAA", "type": "public-key",
              "response": {"clientDataJSON": "AAAA", "attestationObject": "AAAA",
                           "authenticatorData": "AAAA", "signature": "AAAA", "userHandle": "AAAA"}}
SUBSCRIPTION = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "k" * 87, "auth": "a" * 22}}

# "METHOD /path" -> the bodies to start from ({} : takes no body).
REQUESTS: dict[str, list[dict]] = {
    "GET /api/health": [{}],
    # The Mini App and what both front ends read
    "POST /api/auth": [{"init_data": "user=%7B%22id%22%3A1%7D&auth_date=1&hash=abc"}],
    "GET /api/me": [{}],
    "GET /api/web/me": [{}],
    "GET /api/history-status": [{}],
    "GET /api/workouts": [{}],
    "GET /api/load": [{}],
    "GET /api/calendar": [{}],
    "GET /api/today": [{}],
    "GET /api/health-metrics": [{}],
    "GET /api/health-day": [{}],
    "GET /api/health-day/latest": [{}],
    "GET /api/goals": [{}],
    "GET /api/records": [{}],
    "GET /api/activities": [{}],
    "GET /api/activities/month": [{}],
    "GET /api/muscles": [{}],
    "GET /api/activities/{activity_id}": [{}],
    "GET /api/notifications": [{}],
    "GET /api/notifications/unread": [{}],
    "POST /api/notifications/read": [{"ids": [1, 2], "all": False}],
    "GET /api/sync-status": [{}],
    "POST /api/sync": [{}],
    # Logging in
    "GET /api/web/auth/sender": [{}],
    "POST /api/web/auth/register": [
        {"email": "new@example.com", "password": PASSWORD, "display_name": "Dana", "accept_terms": True}],
    "POST /api/web/auth/verify": [{"token": "abc"}],
    "POST /api/web/auth/link": [{"token": "abc", "email": EMAIL, "password": PASSWORD, "display_name": "Dana"}],
    "POST /api/web/auth/telegram-link": [{}],
    "POST /api/web/auth/login": [{"email": EMAIL, "password": PASSWORD}],
    "POST /api/web/auth/refresh": [{}],
    "POST /api/web/auth/logout-all": [{}],
    "POST /api/web/auth/logout": [{}],
    "POST /api/web/auth/password/forgot": [{"email": EMAIL}],
    "POST /api/web/auth/password/reset": [{"token": "abc", "password": PASSWORD}],
    "GET /api/web/auth/passkeys": [{}],
    "POST /api/web/auth/passkeys/register/start": [{}],
    "POST /api/web/auth/passkeys/register/finish": [{"flow": "abc", "credential": CREDENTIAL}],
    "POST /api/web/auth/passkeys/{passkey_id}/delete": [{}],
    "POST /api/web/auth/passkeys/login/start": [{}],
    "POST /api/web/auth/passkeys/login/finish": [{"flow": "abc", "credential": CREDENTIAL}],
    "POST /api/garmin/connect": [{"email": EMAIL, "password": PASSWORD, "summary_hour": 21}],
    # Phone notifications, the picture, the widget
    "GET /api/push/key": [{}],
    "POST /api/push/subscribe": [SUBSCRIPTION],
    "POST /api/push/unsubscribe": [{"endpoint": SUBSCRIPTION["endpoint"]}],
    "GET /api/avatar": [{}],
    "PUT /api/avatar": [{"photo": "/9j/AAAA", "initials": "OD"}],
    "GET /api/widget/data": [{}],
    "GET /api/widget/key": [{}],
    "POST /api/widget/key": [{}],
    "POST /api/widget/key/revoke": [{}],
    # The coach
    "GET /api/chat/history": [{}],
    "GET /api/chat/cards": [{}],
    "POST /api/chat/send": [{"text": "איך ישנתי?"}],
    "POST /api/chat/card": [
        {"action": "workout_save", "workout_id": 1, "day": "TODAY", "proposal_id": "abc"},
        {"action": "week_keep", "proposal_id": "abc"}],
    "GET /api/chat/job/{job_id}": [{}],
    "GET /api/chat/builder": [{}],
    "POST /api/chat/build": [{"sport": "running", "mode": "t", "amount": 45, "focus": "easy", "day": "TODAY"}],
    # The week, calories, workouts by hand, the goal race
    "GET /api/schedule": [{}],
    "GET /api/workouts/{workout_id}": [{}],
    "GET /api/exercises": [{}],
    "GET /api/calories": [{}],
    "GET /api/manual": [{}],
    "POST /api/planner/action": [
        {"action": "workout_move", "workout_id": 1, "date": "TODAY"},
        {"action": "workout_send", "workout_id": 1, "date": "TODAY"},
        {"action": "workout_edit", "workout_id": 1, "spec": SPEC},
        {"action": "workout_file", "workout_id": 1, "format": "zwo"},
        {"action": "workout_delete", "workout_id": 1},
        {"action": "cal_target", "calories": 2000},
        {"action": "cal_add", "calories": 300},
        {"action": "cal_delete", "entry_id": 1},
        {"action": "cal_burn", "calories": 2500},
        {"action": "cal_burn_average"},
        {"action": "cal_reminders", "hours": [9, 20]},
        {"action": "manual_add", "type": "running", "day_offset": 0, "minutes": 30, "distance_m": 5000, "effort": 5},
        {"action": "manual_delete", "activity_id": 1},
        {"action": "race_save", "name": "מרתון", "date": "TODAY", "distance_m": 42195, "target_seconds": 14400},
        {"action": "race_delete"}],
    # Settings and feedback
    "GET /api/settings": [{}],
    "PUT /api/settings": [{
        "daily_summary_hour": 21, "weekly_summary_day": 6, "weekly_summary_hour": 20, "notify_post_workout": True,
        "notify_anomalies": True, "sleep_target_minutes": 480, "gender_choice": "male"}],
    "GET /api/settings/profile": [{}],
    "GET /api/settings/usage": [{}],
    "POST /api/settings/action": [{"action": "delete_note", "note_id": 1}, {"action": "clear_notes"}],
    "POST /api/settings/delete": [{"password": PASSWORD, "confirm": "מחק"}],
    "POST /api/feedback": [{"category": "bug", "text": "הגרף ריק", "context": "settings"}],
    # The owner's dashboard
    "GET /api/admin/report": [{}],
    "GET /api/admin/member/{member_id}": [{}],
    "POST /api/admin/incidents/{incident_id}/ack": [{}],
    "POST /api/admin/feedback/{feedback_id}/status": [{"status": "read"}],
    "POST /api/admin/feedback/{feedback_id}/reply": [{"text": "תודה, תוקן"}],
    "POST /api/admin/users/{member_id}/limit": [{"usd": 30}],
    "POST /api/admin/users/{member_id}/delete": [{"confirm": "nobody"}],
    "POST /api/admin/requests/telegram/{chat_id}": [{"approve": True}],
    "POST /api/admin/requests/web/{signup_id}": [{"approve": True}],
}

# What the worker answers when a job crashed and was caught.
CRASHED = "משהו השתבש אצלי"
# Not run: deleting the member ends the test's own login.
NOT_RUN = {"delete_account"}


# A route outside the routers that carry the check themselves. One line in
# app/webapp.py covers all of them, and turns these back into real tests:
#   FastAPI(..., dependencies=[Depends(require_clean_input)])
NOT_YET = "app/webapp.py does not apply require_clean_input to every route"


def _routes() -> dict[str, APIRoute]:
    return {
        f"{method} {route.path}": route
        for route in app.routes if isinstance(route, APIRoute)
        for method in route.methods - {"HEAD", "OPTIONS"}
    }


def _guarded(name: str) -> bool:
    """Whether bodies sent here are checked by app/core/clean_input.py."""
    return any(d.call is require_clean_input for d in _routes()[name].dependant.dependencies)


def test_every_route_has_a_row():
    assert set(_routes()) == set(REQUESTS)


def _dated(body):
    today = clock.today().isoformat()
    return json.loads(json.dumps(body).replace('"TODAY"', f'"{today}"'))


def _paths(node, prefix=()):
    """Every position inside a JSON value."""
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, value in items:
        yield (*prefix, key)
        yield from _paths(value, (*prefix, key))


def _mutations(body: dict):
    """The body itself, then every copy of it with one value replaced or missing."""
    yield "as is", body
    for path in _paths(body):
        for value in (*BAD_VALUES, "missing"):
            changed = copy.deepcopy(body)
            parent = changed
            for step in path[:-1]:
                parent = parent[step]
            if value == "missing":
                del parent[path[-1]]
            else:
                parent[path[-1]] = value
            yield f"{'.'.join(map(str, path))}={value!r:.60}", changed


@pytest.fixture
def world(admin_db, client, monkeypatch):  # noqa: F811
    """A member who is also the owner, with one of everything the forms act on."""
    me = User(id=1, telegram_chat_id=None, is_active=True, is_admin=True, daily_calorie_target=2000, email=EMAIL,
              hashed_password=hash_password(PASSWORD))
    admin_db.add(me)
    admin_db.commit()
    workout, errors = parse_workout({**SPEC, "date": clock.today().isoformat()})
    assert not errors
    row = workout_service.save_workout(admin_db, 1, workout)
    row.status, row.scheduled_for = STATUS_PLANNED, clock.today() + timedelta(days=1)
    admin_db.add_all([row, CalorieEntry(user_id=1, entry_date=clock.today(), calories=100),
                      CoachNote(user_id=1, text="note"),
                      Feedback(user_id=1, channel="web", category="bug", text="hello")])
    admin_db.commit()
    key = widget.create_key(admin_db, 1)

    # Only the values are under test, not how often they may be sent.
    monkeypatch.setattr("app.services.rate_limit.hit", lambda *a, **k: True)
    monkeypatch.setattr(settings, "vapid_public_key", "public")
    monkeypatch.setattr(settings, "vapid_private_key", "private")
    monkeypatch.setattr(settings, "vapid_subject", "mailto:owner@example.com")
    monkeypatch.setattr(settings, "telegram_bot_username", "test_bot")
    monkeypatch.setattr("app.services.garmin_handoff.is_configured", lambda: True)

    def refuse(*_a, **_k):
        raise GarminAuthError("no Garmin in tests")

    monkeypatch.setattr("app.routers.web_garmin.login_to_garmin", refuse)
    quiet = TestClient(app, raise_server_exceptions=False)
    return SimpleNamespace(
        http=quiet, widget_key=key,
        headers={"Authorization": f"Bearer {create_miniapp_token(1)}", CSRF_HEADER: CSRF_VALUE},
    )


def _send(world, name: str, url: str, content: bytes | None = None, content_type: str = "application/json"):
    method = name.split(" ")[0]
    headers = dict(world.headers)
    if name == "GET /api/widget/data":
        headers["Authorization"] = f"Bearer {world.widget_key}"
    if content is not None:
        headers["Content-Type"] = content_type
    return world.http.request(method, url, headers=headers, content=content)


def _plain_url(route: APIRoute) -> str:
    url = route.path
    for param in route.dependant.path_params:
        url = url.replace("{%s}" % param.name, "1")
    required = {"q": "squat", "section": "overview", "month": "2026-09"}
    query = "&".join(f"{p.name}={required[p.name]}" for p in route.dependant.query_params if p.name in required)
    return f"{url}?{query}" if query else url


@pytest.mark.parametrize("name", sorted(REQUESTS))
def test_no_value_in_the_address_gives_a_500(world, outbox, name):  # noqa: F811
    route = _routes()[name]
    outbox.side_effect = lambda *a, **k: celery_dumps(k)
    body = json.dumps(_dated(REQUESTS[name][0])).encode() if name.split(" ")[0] != "GET" else None
    failures = []
    assert _send(world, name, _plain_url(route), body).status_code < 500
    for param in route.dependant.path_params:
        for value in BAD_IN_URL:
            url = route.path.replace("{%s}" % param.name, value)
            if _send(world, name, url, body).status_code >= 500:
                failures.append(url[:120])
    base = _plain_url(route)
    for param in route.dependant.query_params:
        for value in BAD_IN_URL:
            url = f"{base}{'&' if '?' in base else '?'}{param.name}={value}"
            if _send(world, name, url, body).status_code >= 500:
                failures.append(url[:120])
    assert not failures, f"{len(failures)} failures:\n" + "\n".join(failures)


@pytest.mark.parametrize("name", sorted(n for n in REQUESTS if not n.startswith("GET ")))
def test_no_body_gives_a_500(world, outbox, name):  # noqa: F811
    route = _routes()[name]
    if route.body_field is not None and not _guarded(name):
        pytest.fail(NOT_YET)
    # As the real queue does: what can't be written to it fails here too.
    outbox.side_effect = lambda *a, **k: celery_dumps(k)
    url, failures = _plain_url(route), []
    for raw in RAW_BODIES:
        if _send(world, name, url, raw).status_code >= 500:
            failures.append(f"raw {raw[:30]!r}")
        if _send(world, name, url, raw, "text/plain").status_code >= 500:
            failures.append(f"as text: {raw[:30]!r}")
    if route.body_field is not None:
        for request in REQUESTS[name]:
            for label, body in _mutations(_dated(request)):
                if _send(world, name, url, json.dumps(body).encode()).status_code >= 500:
                    failures.append(f"{request.get('action', '')} {label}")
    assert not failures, f"{len(failures)} failures:\n" + "\n".join(failures)


QUEUED = [
    (name, i) for name in ("POST /api/chat/card", "POST /api/planner/action", "POST /api/settings/action",
                           "POST /api/feedback", "POST /api/admin/feedback/{feedback_id}/status",
                           "POST /api/admin/feedback/{feedback_id}/reply", "POST /api/admin/users/{member_id}/limit",
                           "POST /api/admin/users/{member_id}/delete", "POST /api/admin/requests/telegram/{chat_id}",
                           "POST /api/admin/requests/web/{signup_id}", "POST /api/admin/incidents/{incident_id}/ack")
    for i in range(len(REQUESTS[name]))
]


@pytest.mark.parametrize("name, index", QUEUED, ids=lambda v: str(v))
def test_whatever_is_accepted_does_not_crash_the_worker(world, outbox, name, index):  # noqa: F811
    route, request = _routes()[name], _dated(REQUESTS[name][index])
    if route.body_field is not None and not _guarded(name):
        pytest.fail(NOT_YET)
    failures = []

    def run(label: str) -> None:
        for call in outbox.call_args_list:
            task = tasks.celery_app.tasks[call.args[0]]
            args = json.loads(celery_dumps(call.kwargs["args"]))
            if NOT_RUN & {a for a in args if isinstance(a, str)}:
                continue
            outbox.reset_mock()  # what the task queues in turn is not run
            try:
                result = task.run(*args)
            except Exception as exc:
                failures.append(f"{label}: {type(exc).__name__}")
                continue
            if isinstance(result, dict) and CRASHED in str(result.get("message")):
                failures.append(f"{label}: crashed")

    urls = [_plain_url(route)] + [
        route.path.replace("{%s}" % p.name, v) for p in route.dependant.path_params for v in BAD_IN_URL
    ]
    with patch("app.tasks.send_telegram_message"), patch("app.core.telegram_client.send_telegram_message"), \
            patch("app.services.delivery.send_telegram_message"), patch("app.services.push._send_one", return_value=None):
        for url in urls:
            outbox.reset_mock()
            _send(world, name, url, json.dumps(request).encode())
            run(url[:100])
        for label, body in _mutations(request):
            outbox.reset_mock()
            _send(world, name, urls[0], json.dumps(body).encode())
            run(label)
    assert not failures, f"{len(failures)} failures:\n" + "\n".join(failures)


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "é", "\x01", "%00", "a" * 7000, "null"])
def test_no_login_token_gives_a_500(world, token):
    for path in ("/api/me", "/api/widget/data"):
        assert world.http.get(path, headers={"Authorization": f"Bearer {token}".encode()}).status_code == 401
    for method, path, cookie in (("GET", "/api/me", "ga_access"), ("POST", "/api/web/auth/refresh", "ga_refresh")):
        headers = {CSRF_HEADER: CSRF_VALUE, "Cookie": f"{cookie}={token}".encode()}
        assert world.http.request(method, path, headers=headers).status_code == 401
