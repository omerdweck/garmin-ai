# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
How often things may be tried, and what the answers and their timing give away.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core import security
from app.core.config import settings
from app.models.audit_event import AuditEvent
from app.routers import web_auth as web_auth_routes
from app.services import audit, rate_limit
from app.services.sync_lock import _redis
from app.webapp import app
from tests.test_web_auth_api import (  # noqa: F401
    CSRF,
    PASSWORD,
    _emails,
    _login,
    _member,
    _register,
    admin_db,
    client,
    migrated,
    outbox,
)

WRONG = "wrong password!!"


def _from(ip: str) -> TestClient:
    """A visitor at this address, as Caddy passes it on (uvicorn --proxy-headers)."""
    return TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"), headers={"X-Forwarded-For": ip})


# --- the counter -----------------------------------------------------------------

def test_a_counter_that_lost_its_clock_gets_one_again():
    """A crash between counting and setting the expiry must not lock someone out for ever."""
    _redis().delete("ratelimit:t")
    _redis().set("ratelimit:t", 5)  # as INCR alone would leave it
    assert rate_limit.hit("t", 5) is False
    assert 0 < _redis().ttl("ratelimit:t") <= rate_limit.WINDOW_SECONDS
    _redis().delete("ratelimit:t")


def test_the_window_is_not_extended_by_more_attempts():
    _redis().delete("ratelimit:t")
    rate_limit.hit("t", 5, window_seconds=100)
    _redis().expire("ratelimit:t", 40)
    rate_limit.hit("t", 5, window_seconds=100)
    assert _redis().ttl("ratelimit:t") <= 40
    _redis().delete("ratelimit:t")


@pytest.mark.parametrize(
    "ip, network",
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("testclient", "testclient"),
    ],
)
def test_one_ipv6_customer_is_one_visitor(ip, network):
    """A home gets 2^64 IPv6 addresses: counting each one apart would be no limit at all."""
    assert rate_limit.network(ip) == network


# --- login -----------------------------------------------------------------------

def test_a_stranger_cannot_lock_the_owner_out(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    stranger, owner = _from("203.0.113.7"), _from("198.51.100.4")
    codes = [_login(stranger, password=WRONG).status_code for _ in range(12)]
    assert codes == [401] * settings.web_login_attempts_per_email + [429] * (12 - settings.web_login_attempts_per_email)
    assert _login(owner).status_code == 200


def test_guessing_one_account_from_many_places_still_ends(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    ceiling = web_auth_routes.LOGIN_CEILING_PER_EMAIL
    codes = [_login(_from(f"203.0.113.{i // 5}"), password=WRONG).status_code for i in range(ceiling + 5)]
    assert codes == [401] * ceiling + [429] * 5


def test_failed_passkey_logins_are_limited(client, admin_db):
    body = {"flow": "nope", "credential": {}}
    codes = [
        client.post("/api/web/auth/passkeys/login/finish", json=body, headers=CSRF).status_code
        for _ in range(settings.web_login_attempts_per_ip + 3)
    ]
    assert codes == [401] * settings.web_login_attempts_per_ip + [429] * 3
    # Each one writes a line to the security log: without the limit anyone could fill the table.
    assert len(admin_db.exec(select(AuditEvent)).all()) == settings.web_login_attempts_per_ip


@pytest.mark.parametrize("password", ["a null \x00 inside it", "\x00" * 12])
def test_a_null_character_is_a_wrong_password_not_a_crash(client, admin_db, outbox, password):
    _member(client, admin_db, outbox)
    strict = TestClient(app, raise_server_exceptions=False)
    assert _login(strict, password=password).status_code == 401
    assert _login(strict, email="nobody@example.com", password=password).status_code == 401
    assert _register(strict, email="new@example.com", password=password).status_code == 422


# --- the data reads ---------------------------------------------------------------

def test_reads_have_a_ceiling_far_above_ordinary_use(client, admin_db, outbox, monkeypatch):
    from app.routers import miniapp

    assert miniapp.REQUESTS_PER_MINUTE >= 600
    user_id = _member(client, admin_db, outbox)
    other_id = _member(client, admin_db, outbox, email="noa@example.com")
    _login(client)
    noa = TestClient(app)
    _login(noa, email="noa@example.com")
    _redis().set(f"ratelimit:api:{user_id}", miniapp.REQUESTS_PER_MINUTE - 1, ex=60)
    assert client.get("/api/me").status_code == 200
    refused = client.get("/api/me")
    assert refused.status_code == 429 and "יותר מדי" in refused.json()["detail"]
    assert noa.get("/api/me").json()["user_id"] == other_id  # one member's flood is their own


# --- who is registered ---------------------------------------------------------------

@pytest.fixture
def hashing(monkeypatch):
    """
    What was hashed during a request. A bcrypt takes ~200 ms and the rest a
    few, so the same number of them is the same time - counted, since a clock
    on a busy machine fails tests at random.
    """
    done = []
    for name in ("hash", "verify", "dummy_verify"):
        real = getattr(security.pwd_context, name)
        monkeypatch.setattr(
            security.pwd_context, name, lambda *a, _real=real, _name=name, **k: (done.append(_name), _real(*a, **k))[1]
        )
    return done


def test_register_takes_as_long_for_a_known_address(client, admin_db, outbox, hashing):
    """Skipped for a member's address, the clock names the members."""
    _member(client, admin_db, outbox)
    hashing.clear()
    assert _register(client).status_code == 202
    known = hashing.copy()
    hashing.clear()
    assert _register(client, email="new@example.com").status_code == 202
    assert known == hashing == ["hash"]


def test_login_takes_as_long_for_an_unknown_address(client, admin_db, outbox, hashing):
    _member(client, admin_db, outbox)
    hashing.clear()
    assert _login(client, password=WRONG).status_code == 401
    known = hashing.copy()
    hashing.clear()
    assert _login(client, email="nobody@example.com", password=WRONG).status_code == 401
    assert known == hashing == ["verify"]


def test_forgot_does_nothing_about_the_address_before_it_answers(client, admin_db, outbox, monkeypatch):
    """
    A known address costs a token, a commit and a queued email; an unknown
    one costs nothing. So all of it happens after the answer has been sent.
    """
    from fastapi import BackgroundTasks

    _member(client, admin_db, outbox)
    outbox.reset_mock()
    later = []
    monkeypatch.setattr(BackgroundTasks, "add_task", lambda self, fn, *a, **k: later.append((fn, a, k)))

    for email in ("dana@example.com", "nobody@example.com"):
        answer = client.post("/api/web/auth/password/forgot", json={"email": email}, headers=CSRF)
        assert (answer.status_code, answer.json()) == (202, {"status": "check_email"})
    assert _emails(outbox) == [] and len(later) == 2

    for fn, args, kwargs in later:
        fn(*args, **kwargs)
    [(to, _, _)] = _emails(outbox)
    assert to == "dana@example.com"


def test_a_failing_queue_does_not_name_the_members(client, admin_db, outbox):
    """With Redis down only a member's address has an email to queue, and only it would have failed."""
    _member(client, admin_db, outbox)
    outbox.side_effect = RuntimeError("redis is down")
    strict = TestClient(app, raise_server_exceptions=False)
    codes = {
        strict.post("/api/web/auth/password/forgot", json={"email": e}, headers=CSRF).status_code
        for e in ("dana@example.com", "nobody@example.com")
    }
    assert codes == {202}


def test_the_log_of_failed_logins_names_the_account_but_never_the_address(client, admin_db, outbox):
    user_id = _member(client, admin_db, outbox)
    _login(client, password=WRONG)
    _login(client, email="stranger@example.com", password=PASSWORD)
    rows = admin_db.exec(select(AuditEvent).where(AuditEvent.event == audit.LOGIN_FAILED).order_by(AuditEvent.id)).all()
    assert [r.user_id for r in rows] == [user_id, None]
    assert "@" not in repr([(r.detail, r.ip) for r in rows])
