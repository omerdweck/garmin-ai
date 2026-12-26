"""
CSRF, by enumeration: with a member's (and the owner's) cookies, a change
without our own header is refused on every route - also one added tomorrow.
Another site can make the browser send the cookies, never the header.
"""

import pytest
from fastapi.routing import APIRoute

from app.core.config import settings
from app.core.web_cookies import CSRF_HEADER, CSRF_VALUE
from app.models.user import User
from app.webapp import app
from tests.test_web_auth_api import _login, _member, admin_db, client, migrated, outbox  # noqa: F401

SAFE = {"GET", "HEAD", "OPTIONS"}
# Signed by Telegram inside the body; reads no cookie and sets none.
NO_COOKIES = {"POST /api/auth"}

CHANGES = sorted(
    f"{method} {route.path}"
    for route in app.routes if isinstance(route, APIRoute)
    for method in route.methods - SAFE
)


def _fill(path: str) -> str:
    return "/".join("1" if part.startswith("{") else part for part in path.split("/"))


@pytest.fixture
def owner(client, admin_db, outbox, monkeypatch):  # noqa: F811
    user = admin_db.get(User, _member(client, admin_db, outbox))
    user.telegram_chat_id = 4242
    admin_db.add(user)
    admin_db.commit()
    monkeypatch.setattr(settings, "admin_chat_id", 4242)
    assert _login(client).status_code == 200
    outbox.reset_mock()
    return client


def test_there_are_routes_to_check():
    assert len(CHANGES) > 25


@pytest.mark.parametrize("headers", [{}, {CSRF_HEADER: "something-else"}], ids=["no header", "wrong header"])
def test_a_change_without_the_header_is_refused(owner, outbox, headers):  # noqa: F811
    let_in = []
    for name in CHANGES:
        if name in NO_COOKIES:
            continue
        method, path = name.split(" ")
        # As a form on another site sends it, and as JSON.
        for body in ({"content": "x=1", "headers": {**headers, "Content-Type": "application/x-www-form-urlencoded"}},
                     {"json": {}, "headers": headers}):
            response = owner.request(method, _fill(path), **body)
            if response.status_code != 403:
                let_in.append(f"{name}: {response.status_code} {response.text[:200]}")
    assert not let_in, "\n".join(let_in)
    outbox.assert_not_called()


def test_no_read_changes_anything_by_method():
    """GET needs no header, so no GET may share a handler with a change."""
    mixed = [r.path for r in app.routes if isinstance(r, APIRoute) and r.methods & SAFE and r.methods - SAFE]
    assert mixed == []


def test_the_owners_cookies_with_the_header_do_reach_the_routes(owner):
    """Otherwise the 403s above could be about something else."""
    response = owner.post("/api/web/auth/logout-all", headers={CSRF_HEADER: CSRF_VALUE})
    assert response.status_code != 403
