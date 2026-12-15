# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Passkeys on the website, end to end as web_rw: adding one while logged in,
logging in with it, and every way a forged or replayed answer is refused.
The device is a software authenticator, so py_webauthn's real checks run.
"""

from sqlmodel import select

from app.core.config import settings
from app.core.web_cookies import ACCESS_COOKIE
from app.models.audit_event import AuditEvent
from app.models.passkey import Passkey
from app.services import web_auth
from tests.fake_authenticator import FakeAuthenticator
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401

ORIGIN = "https://garmin.example"


def _device(**kw):
    return FakeAuthenticator("garmin.example", ORIGIN, **kw)


def _add_passkey(client, device):
    start = client.post("/api/web/auth/passkeys/register/start", headers=CSRF)
    assert start.status_code == 200, start.text
    body = start.json()
    assert body["options"]["rp"]["id"] == "garmin.example"
    return client.post(
        "/api/web/auth/passkeys/register/finish",
        json={"flow": body["flow"], "credential": device.register(body["options"])},
        headers={**CSRF, "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1"},
    )


def _passkey_login(client, device, origin=None):
    start = client.post("/api/web/auth/passkeys/login/start", headers=CSRF).json()
    return client.post(
        "/api/web/auth/passkeys/login/finish",
        json={"flow": start["flow"], "credential": device.login(start["options"], origin)},
        headers=CSRF,
    )


def _logged_in_member(client, admin_db, outbox):
    user_id = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    return user_id


def test_add_a_passkey_and_log_in_with_it(client, admin_db, outbox):
    user_id = _logged_in_member(client, admin_db, outbox)
    device = _device()
    assert _add_passkey(client, device).status_code == 200

    [row] = client.get("/api/web/auth/passkeys").json()["passkeys"]
    assert row["name"] == "iPhone · Safari" and row["last_used_at"] is None

    client.cookies.clear()
    assert client.get("/api/web/me").status_code == 401
    answer = _passkey_login(client, device)
    assert answer.status_code == 200, answer.text
    assert ACCESS_COOKIE in client.cookies
    assert client.get("/api/web/me").status_code == 200

    passkey = admin_db.exec(select(Passkey).where(Passkey.user_id == user_id)).one()
    admin_db.refresh(passkey)
    assert passkey.sign_count == 1 and passkey.last_used_at is not None
    events = [e.event for e in admin_db.exec(select(AuditEvent).where(AuditEvent.user_id == user_id))]
    assert "passkey_added" in events and events.count("login") == 2


def test_a_challenge_works_once(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    device = _device()
    _add_passkey(client, device)
    client.cookies.clear()

    start = client.post("/api/web/auth/passkeys/login/start", headers=CSRF).json()
    signed = device.login(start["options"])
    first = client.post("/api/web/auth/passkeys/login/finish", json={"flow": start["flow"], "credential": signed}, headers=CSRF)
    again = client.post("/api/web/auth/passkeys/login/finish", json={"flow": start["flow"], "credential": signed}, headers=CSRF)
    assert first.status_code == 200 and again.status_code == 401


def test_another_site_cannot_use_the_answer(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    device = _device()
    _add_passkey(client, device)
    client.cookies.clear()
    assert _passkey_login(client, device, origin="https://evil.example").status_code == 401
    assert ACCESS_COOKIE not in client.cookies


def test_a_different_key_with_the_same_id_is_refused(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    device = _device()
    _add_passkey(client, device)
    client.cookies.clear()
    forger = _device()
    forger.credential_id = device.credential_id
    assert _passkey_login(client, forger).status_code == 401


def test_the_device_must_check_its_owner(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    refused = _add_passkey(client, _device(user_verified=False))
    assert refused.status_code == 400
    assert client.get("/api/web/auth/passkeys").json()["passkeys"] == []


def test_an_unknown_passkey_logs_no_one_in(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    client.cookies.clear()
    assert _passkey_login(client, _device()).status_code == 401


def test_adding_needs_a_login_and_the_header(client, admin_db, outbox):
    _member(client, admin_db, outbox)
    assert client.post("/api/web/auth/passkeys/register/start", headers=CSRF).status_code == 401
    _login(client)
    assert client.post("/api/web/auth/passkeys/register/start").status_code == 403


def test_removing_a_passkey_ends_its_logins(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    device = _device()
    _add_passkey(client, device)
    [row] = client.get("/api/web/auth/passkeys").json()["passkeys"]
    assert client.post(f"/api/web/auth/passkeys/{row['id']}/delete", headers=CSRF).status_code == 200
    client.cookies.clear()
    assert _passkey_login(client, device).status_code == 401


def test_no_one_removes_someone_elses_passkey(client, admin_db, outbox):
    _logged_in_member(client, admin_db, outbox)
    _add_passkey(client, _device())
    [row] = client.get("/api/web/auth/passkeys").json()["passkeys"]
    client.cookies.clear()
    _member(client, admin_db, outbox, email="noa@example.com")
    _login(client, email="noa@example.com")
    assert client.post(f"/api/web/auth/passkeys/{row['id']}/delete", headers=CSRF).status_code == 404
    assert admin_db.exec(select(Passkey)).first() is not None


def test_a_closed_account_cannot_log_in_with_its_passkey(client, admin_db, outbox):
    user_id = _logged_in_member(client, admin_db, outbox)
    device = _device()
    _add_passkey(client, device)
    assert web_auth.undo_link(admin_db, user_id)  # "that wasn't me" removes the login and its passkeys
    client.cookies.clear()
    assert _passkey_login(client, device).status_code == 401


def test_the_site_comes_from_the_website_address(monkeypatch):
    from app.services import passkeys

    monkeypatch.setattr(settings, "miniapp_url", "https://coach.example/app/")
    monkeypatch.setattr(settings, "webauthn_rp_id", "")
    monkeypatch.setattr(settings, "webauthn_origins", "")
    assert passkeys.rp_id() == "coach.example" and passkeys.origins() == ["https://coach.example"]
