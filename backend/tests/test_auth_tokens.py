# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Forged and borrowed tokens, and the cookies that carry the real ones.
"""

import base64
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

from app.core import security
from app.core.config import settings
from app.core.telegram_webapp import InitDataError, validate_init_data
from app.main import app as local_app
from app.models.user import User
from app.services import web_auth
from app.webapp import app
from tests.test_miniapp_auth import sign_init_data
from tests.test_web_auth_api import (  # noqa: F401
    ACCESS_COOKIE,
    CSRF,
    REFRESH_COOKIE,
    _login,
    _member,
    admin_db,
    client,
    migrated,
    outbox,
)


def _b64(data) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _in(minutes: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def _forgeries(claims: dict) -> dict:
    """The claims of a good token, in every wrapping that must not be believed."""
    good = jwt.encode(claims, settings.secret_key, algorithm="HS256")
    head, body, signature = good.split(".")
    as_admin = _b64({**claims, "sub": "999", "exp": int(_in(5).timestamp())})
    other = {"web": "miniapp", "miniapp": "web"}[claims["aud"]]
    no_audience = {k: v for k, v in claims.items() if k != "aud"}
    return {
        "alg none, no signature": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{body}.",
        "alg None, old signature": f"{_b64({'alg': 'None', 'typ': 'JWT'})}.{body}.{signature}",
        "signed with another key": jwt.encode(claims, "another-key-of-a-decent-length-for-hs256", algorithm="HS256"),
        "signed with an empty key": f"{head}.{body}.{_b64(b'')}",
        "another algorithm, our key": jwt.encode(claims, settings.secret_key, algorithm="HS512"),
        "changed after signing": f"{head}.{as_admin}.{signature}",
        "for the other audience": jwt.encode({**claims, "aud": other}, settings.secret_key, algorithm="HS256"),
        "for no audience": jwt.encode(no_audience, settings.secret_key, algorithm="HS256"),
        "expired": jwt.encode({**claims, "exp": _in(-1)}, settings.secret_key, algorithm="HS256"),
        "no user in it": jwt.encode({k: v for k, v in claims.items() if k != "sub"}, settings.secret_key, algorithm="HS256"),
        "nonsense": "a.b.c",
    }


@pytest.fixture
def person(client, admin_db):
    user = User(telegram_chat_id=1, email="a@example.com", is_active=True)
    admin_db.add(user)
    admin_db.commit()
    web_session, _ = web_auth.start_session(admin_db, user.id, None)
    return user.id, web_session.id


def test_a_forged_website_token_opens_nothing(client, person):
    user_id, session_id = person
    claims = {"sub": str(user_id), "sid": session_id, "aud": "web", "exp": _in(5)}
    for what, token in {"the real one": jwt.encode(claims, settings.secret_key, algorithm="HS256"), **_forgeries(claims)}.items():
        who = TestClient(app)
        who.cookies.set(ACCESS_COOKIE, token, path="/api")
        assert who.get("/api/me").status_code == (200 if what == "the real one" else 401), what


def test_a_forged_miniapp_token_opens_nothing(client, person):
    claims = {"sub": str(person[0]), "aud": "miniapp", "exp": _in(5)}
    for what, token in {"the real one": jwt.encode(claims, settings.secret_key, algorithm="HS256"), **_forgeries(claims)}.items():
        answer = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        assert answer.status_code == (200 if what == "the real one" else 401), what


def test_a_website_token_is_not_a_bearer_token_and_the_other_way_round(client, person):
    web, mini = security.create_web_token(*person), security.create_miniapp_token(person[0])
    assert client.get("/api/me", headers={"Authorization": f"Bearer {web}"}).status_code == 401
    client.cookies.set(ACCESS_COOKIE, mini, path="/api")
    assert client.get("/api/me").status_code == 401


def test_how_long_the_real_ones_live():
    def minutes(token, audience):
        exp = jwt.decode(token, settings.secret_key, algorithms=["HS256"], audience=audience)["exp"]
        return (exp - datetime.now(timezone.utc).timestamp()) / 60

    assert minutes(security.create_web_token(1, 1), "web") <= 15
    assert minutes(security.create_miniapp_token(1), "miniapp") <= 60


# --- the cookies --------------------------------------------------------------------

def test_the_cookies_flags_in_production(client, admin_db, outbox, monkeypatch):
    _member(client, admin_db, outbox)
    monkeypatch.setattr(settings, "web_cookie_secure", True)
    flags = {
        c.split("=", 1)[0]: {part.strip().lower() for part in c.split(";")[1:]}
        for c in _login(client).headers.get_list("set-cookie")
    }
    assert flags == {
        ACCESS_COOKIE: {"httponly", "secure", "samesite=lax", "path=/api", "max-age=900"},
        REFRESH_COOKIE: {"httponly", "secure", "samesite=strict", "path=/api/web/auth", "max-age=2592000"},
    }  # and no Domain: a neighbour on the same parent domain never gets them


@pytest.mark.parametrize("way", ["logout", "logout-all", "password reset"])
def test_a_copied_cookie_dies_with_the_session(client, admin_db, outbox, way):
    """The access token itself has minutes to live; the session behind it is what is checked."""
    user_id = _member(client, admin_db, outbox)
    _login(client)
    thief = TestClient(app, headers=CSRF)
    thief.cookies.set(ACCESS_COOKIE, client.cookies.get(ACCESS_COOKIE), path="/api")
    thief.cookies.set(REFRESH_COOKIE, client.cookies.get(REFRESH_COOKIE), path="/api/web/auth")
    assert thief.get("/api/me").json()["user_id"] == user_id

    if way == "password reset":
        token = web_auth.request_reset(admin_db, "dana@example.com")
        body = {"token": token, "password": "a brand new password"}
        assert client.post("/api/web/auth/password/reset", json=body, headers=CSRF).status_code == 200
    else:
        assert client.post(f"/api/web/auth/{way}", headers=CSRF).status_code == 200
    assert thief.get("/api/me").status_code == 401
    assert thief.post("/api/web/auth/refresh").status_code == 401


# --- Telegram's launch ----------------------------------------------------------------

@pytest.mark.parametrize(
    "made",
    [
        lambda: sign_init_data(1, bot_token="999999:another-bot"),
        lambda: sign_init_data(1, auth_date=1),
        lambda: sign_init_data(1).replace("auth_date=", "auth_date=9"),
        lambda: sign_init_data(1) + "&user=%7B%22id%22%3A2%7D",
        lambda: sign_init_data(1, user='{"id": "not a number"}'),
        lambda: sign_init_data(1, user="[]"),
        lambda: sign_init_data(1, user="null"),
        lambda: sign_init_data(1)[: -10] + "\u05d0" * 10,
        lambda: "hash=\u05d0&user=1",
        lambda: "\x00",
    ],
)
def test_a_launch_telegram_did_not_sign_is_401(client, person, made):
    strict = TestClient(app, raise_server_exceptions=False)
    init_data = made()
    assert strict.post("/api/auth", json={"init_data": init_data}).status_code == 401
    with pytest.raises(InitDataError):
        validate_init_data(init_data, settings.telegram_bot_token, 3600)


# --- the paused website, on the server's own address only -----------------------------------

@pytest.fixture
def local(admin_db):
    return TestClient(local_app, raise_server_exceptions=False)


def test_a_deactivated_members_old_token_is_refused_there_too(local, admin_db):
    user = User(email="a@example.com", is_active=True)
    admin_db.add(user)
    admin_db.commit()
    headers = {"Authorization": f"Bearer {security.create_access_token(user.id)}"}
    assert local.get("/auth/me", headers=headers).status_code == 200
    user.is_active = False
    admin_db.add(user)
    admin_db.commit()
    assert local.get("/auth/me", headers=headers).status_code == 403


def test_a_member_without_a_password_looks_like_nobody_there(local, admin_db):
    admin_db.add(User(email="bot@example.com", telegram_chat_id=1, is_active=True))
    admin_db.commit()
    codes = [
        local.post("/auth/login", json={"email": e, "password": "whatever it is"}).status_code
        for e in ("bot@example.com", "nobody@example.com")
    ]
    assert codes == [401, 401]
