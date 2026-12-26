"""An oversized body is refused before it is read into memory, with or without a declared length."""

import pytest
from fastapi.testclient import TestClient

from app.core.body_limit import MAX_BODY_BYTES
from app.main import app as api_app
from app.services import avatar
from app.webapp import app as web_app

HEADERS = {"X-Requested-With": "garmin-ai", "Content-Type": "application/json"}
LOGIN = "/api/web/auth/login"


def _body(size: int) -> bytes:
    start, end = b'{"email":"a@example.com","password":"', b'"}'
    return start + b"a" * (size - len(start) - len(end)) + end


@pytest.mark.parametrize("app, path", [(web_app, LOGIN), (api_app, "/auth/login")])
def test_a_declared_oversized_body_is_refused(app, path):
    response = TestClient(app).post(path, content=_body(MAX_BODY_BYTES + 1), headers=HEADERS)
    assert response.status_code == 413
    assert response.json()["detail"]


def test_a_chunked_body_is_counted_and_reading_stops_at_the_limit():
    sent = 0

    async def endless():
        nonlocal sent
        while True:
            sent += 1
            yield b"a" * 65536

    # Straight into the app: a test client would collect the whole body first.
    import asyncio

    chunks = endless()
    replies = []

    async def receive():
        return {"type": "http.request", "body": await anext(chunks), "more_body": True}

    async def send(message):
        replies.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "https",
        "path": LOGIN, "raw_path": LOGIN.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()],
        "client": ("127.0.0.1", 1), "server": ("testserver", 443),
    }
    asyncio.run(web_app(scope, receive, send))
    assert replies[0]["status"] == 413
    assert sent == MAX_BODY_BYTES // 65536 + 1


def test_the_largest_profile_picture_passes():
    photo = "data:image/jpeg;base64," + "A" * (avatar.MAX_BYTES * 4 // 3)
    response = TestClient(web_app).put("/api/avatar", json={"photo": photo}, headers=HEADERS)
    assert response.status_code == 401  # stopped by the login check, not by its size


def test_an_ordinary_login_is_unaffected():
    response = TestClient(web_app).post(LOGIN, content=b"{}", headers=HEADERS)
    assert response.status_code == 422
