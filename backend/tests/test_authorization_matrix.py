# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Who may call what: every route the public site has, against everyone who
might call it. A route that is missing from the tables below fails the
test, so a new one can't go out before someone decides who it is for.
"""

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_miniapp_token, create_web_token
from app.models.user import User
from app.services import web_auth
from app.services.sync_lock import _redis
from app.webapp import app
from tests.test_web_auth_api import (  # noqa: F401
    ACCESS_COOKIE,
    CSRF,
    admin_db,
    client,
    migrated,
    outbox,
)

# Open to anyone: the way in, and two facts about the site itself.
PUBLIC = {
    "GET /api/health",
    "GET /api/push/key",
    "GET /api/web/auth/sender",
    "POST /api/auth",
    "POST /api/web/auth/register",
    "POST /api/web/auth/verify",
    "POST /api/web/auth/link",
    "POST /api/web/auth/login",
    "POST /api/web/auth/refresh",
    "POST /api/web/auth/logout",
    "POST /api/web/auth/password/forgot",
    "POST /api/web/auth/password/reset",
    "POST /api/web/auth/passkeys/login/start",
    "POST /api/web/auth/passkeys/login/finish",
}

# Any active member, about themselves only.
MEMBER = {
    "GET /api/me",
    "GET /api/web/me",
    "GET /api/history-status",
    "GET /api/workouts",
    "GET /api/load",
    "GET /api/calendar",
    "GET /api/today",
    "GET /api/health-metrics",
    "GET /api/health-day",
    "GET /api/health-day/latest",
    "GET /api/goals",
    "GET /api/records",
    "GET /api/activities",
    "GET /api/activities/month",
    "GET /api/muscles",
    "GET /api/activities/{activity_id}",
    "GET /api/notifications",
    "GET /api/notifications/unread",
    "POST /api/notifications/read",
    "GET /api/sync-status",
    "POST /api/sync",
    "POST /api/web/auth/telegram-link",
    "POST /api/web/auth/logout-all",
    "GET /api/web/auth/passkeys",
    "POST /api/web/auth/passkeys/register/start",
    "POST /api/web/auth/passkeys/register/finish",
    "POST /api/web/auth/passkeys/{passkey_id}/delete",
    "POST /api/push/subscribe",
    "POST /api/push/unsubscribe",
    "GET /api/avatar",
    "PUT /api/avatar",
    "GET /api/chat/history",
    "GET /api/chat/cards",
    "POST /api/chat/send",
    "POST /api/chat/card",
    "GET /api/chat/job/{job_id}",
    "GET /api/chat/builder",
    "POST /api/chat/build",
    "POST /api/garmin/connect",
    "GET /api/settings",
    "PUT /api/settings",
    "GET /api/settings/profile",
    "GET /api/settings/usage",
    "POST /api/settings/action",
    "POST /api/settings/delete",
    "GET /api/schedule",
    "GET /api/workouts/{workout_id}",
    "GET /api/exercises",
    "GET /api/calories",
    "GET /api/manual",
    "POST /api/planner/action",
    "POST /api/feedback",
    "GET /api/widget/key",
    "POST /api/widget/key",
    "POST /api/widget/key/revoke",
}

ADMIN = {
    "GET /api/admin/report",
    "GET /api/admin/member/{member_id}",
    "POST /api/admin/incidents/{incident_id}/ack",
    "POST /api/admin/feedback/{feedback_id}/status",
    "POST /api/admin/feedback/{feedback_id}/reply",
    "POST /api/admin/users/{member_id}/limit",
    "POST /api/admin/users/{member_id}/delete",
    "POST /api/admin/requests/telegram/{chat_id}",
    "POST /api/admin/requests/web/{signup_id}",
}

# Opened by the widget's own key and by nothing else, a login included.
WIDGET_KEY = {"GET /api/widget/data"}

EVERYTHING = sorted(PUBLIC | MEMBER | ADMIN | WIDGET_KEY)
LOGIN_NEEDED = sorted(MEMBER | ADMIN)
ACTORS = ("a member", "a deactivated member", "an admin", "an admin until a moment ago")


def test_every_route_is_in_the_table():
    routes = {f"{m} {r.path}" for r in app.routes for m in getattr(r, "methods", None) or {"MOUNT"} if m != "HEAD"}
    assert routes == set(EVERYTHING)
    assert len(EVERYTHING) == len(PUBLIC) + len(MEMBER) + len(ADMIN) + len(WIDGET_KEY)  # in one table only


def _call(who, route, **kw):
    method, path = route.split(" ")
    path = path.replace("{job_id}", "00000000-0000-4000-8000-000000000000")
    path = "/".join("999999" if part.startswith("{") else part for part in path.split("/"))
    for key in _redis().scan_iter("ratelimit:*"):
        _redis().delete(key)
    # An empty body: who is asking is settled before what they sent is read.
    return who.request(method, path, **({} if method == "GET" else {"json": {}}), **kw)


@pytest.fixture
def log_in_as(client, admin_db, monkeypatch):
    """The same person two ways: the website's cookie, and the Mini App's token."""
    monkeypatch.setattr(settings, "telegram_bot_username", "bot")

    def _as(actor):
        user = User(
            telegram_chat_id=1, email="a@example.com", is_active=True, is_admin=actor.startswith("an admin")
        )
        admin_db.add(user)
        admin_db.commit()

        def browser():
            web_session, _ = web_auth.start_session(admin_db, user.id, None)
            c = TestClient(app, headers=CSRF, raise_server_exceptions=False)
            c.cookies.set(ACCESS_COOKIE, create_web_token(user.id, web_session.id), path="/api")
            return c

        phone = TestClient(
            app, headers={**CSRF, "Authorization": f"Bearer {create_miniapp_token(user.id)}"},
            raise_server_exceptions=False,
        )
        browser_client = browser()
        if actor == "a deactivated member":
            user.is_active = False
        if actor == "an admin until a moment ago":
            user.is_admin = False
        admin_db.add(user)
        admin_db.commit()
        return (browser_client, phone), browser

    return _as


@pytest.mark.parametrize("route", LOGIN_NEEDED + sorted(WIDGET_KEY))
def test_a_stranger_gets_nothing(client, route):
    assert _call(client, route, headers=CSRF).status_code == 401
    assert _call(client, route, headers={**CSRF, "Authorization": "Bearer nonsense"}).status_code == 401


@pytest.mark.parametrize("actor", ACTORS)
def test_who_may_call_what(log_in_as, actor):
    ways_in, browser = log_in_as(actor)
    wrong = []
    for route in LOGIN_NEEDED:
        allowed = actor != "a deactivated member" and (route in MEMBER or actor == "an admin")
        for name, who in zip(("cookie", "bearer"), ways_in):
            code = _call(who, route).status_code
            # Past the door the empty body or the made-up id may be refused, but never as a stranger.
            good = code not in (401, 403) and code < 500 if allowed else code == 403
            # push and Garmin are not set up in the tests, and say so.
            if not good and not (code == 503 and route in ("POST /api/push/subscribe", "POST /api/garmin/connect")):
                wrong.append((name, route, code))
            if route == "POST /api/web/auth/logout-all" and code == 200:
                ways_in = (browser(), ways_in[1])
    assert wrong == []


def test_a_login_does_not_open_the_widgets_data(log_in_as):
    for who in log_in_as("an admin")[0]:
        assert _call(who, "GET /api/widget/data").status_code == 401


@pytest.mark.parametrize("route", [r for r in EVERYTHING if not r.startswith("GET") and r != "POST /api/auth"])
def test_a_change_with_a_cookie_needs_the_same_site_header(log_in_as, route):
    """What a form on another site would send: the member's cookie, without the header."""
    browser_client = log_in_as("an admin")[0][0]
    browser_client.headers.pop("X-Requested-With")
    answer = _call(browser_client, route)
    assert answer.status_code == 403 and answer.json() == {"detail": "missing request header"}


def test_the_public_routes_say_nothing_about_members(client, admin_db):
    admin_db.add(User(email="dana@example.com", hashed_password="x", is_active=True))
    admin_db.commit()
    for route in sorted(PUBLIC):
        answer = _call(client, route, headers=CSRF)
        assert answer.status_code < 500 and "dana" not in answer.text, route
