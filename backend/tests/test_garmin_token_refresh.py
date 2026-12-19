"""
Refreshed Garmin tokens are kept.

The bug this guards against: Garmin rotates refresh tokens, the library
kept the new pair only in memory, and the next task loaded the retired
token from the database. Every account was disconnected two or three days
after it was linked.
"""

import json
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.core import garmin_client
from app.core.crypto import decrypt, encrypt
from app.core.garmin_client import GarminAuthError
from app.models.audit_event import AuditEvent
from app.models.garmin_account import GarminAccount
from app.services import audit, garmin_session
from app.services.garmin_sync import sync_user_garmin_data
from app.services.sync_lock import _redis


def bundle(name: str) -> str:
    return json.dumps({"di_token": f"access-{name}", "di_refresh_token": f"refresh-{name}", "di_client_id": "c"})


class FakeInner:
    """Stands in for the library's client: just the token state the guard reads."""

    def __init__(self, tokens: str, expiring: bool = True):
        self.tokens = tokens
        self.expiring = expiring

    def dumps(self) -> str:
        return self.tokens

    def loads(self, tokens: str) -> None:
        self.tokens = tokens
        self.expiring = False

    def _token_expires_soon(self) -> bool:
        return self.expiring


class FakeGarmin:
    def __init__(self, tokens: str, expiring: bool = True):
        self.client = FakeInner(tokens, expiring)


@pytest.fixture(autouse=True)
def clean_lock():
    for key in _redis().scan_iter("garmin-token-lock:*"):
        _redis().delete(key)
    yield


def store(session, user, tokens: str) -> None:
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()
    account.encrypted_token = encrypt(tokens)
    session.add(account)
    session.commit()


def stored(session, user) -> str:
    session.expire_all()
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()
    return decrypt(account.encrypted_token)


def test_a_refresh_is_saved_to_the_database(session, make_user):
    user = make_user()
    store(session, user, bundle("old"))
    client = FakeGarmin(bundle("old"))

    def refresh():
        client.client.tokens = bundle("new")

    garmin_session._guard(user.id)(client, refresh)

    assert stored(session, user) == bundle("new")


def test_a_token_another_process_refreshed_is_adopted_not_respent(session, make_user):
    user = make_user()
    # This session opened with "old"; meanwhile another process refreshed to "newer".
    store(session, user, bundle("newer"))
    client = FakeGarmin(bundle("old"))
    calls = []

    garmin_session._guard(user.id)(client, lambda: calls.append("refresh"))

    assert calls == []  # the retired "old" refresh token is never sent
    assert client.client.tokens == bundle("newer")
    assert stored(session, user) == bundle("newer")


def test_an_adopted_token_that_is_also_expiring_is_refreshed_and_saved(session, make_user):
    user = make_user()
    store(session, user, bundle("newer"))
    client = FakeGarmin(bundle("old"))
    client.client.loads = lambda tokens: setattr(client.client, "tokens", tokens)  # stays expiring
    seen = []

    def refresh():
        seen.append(client.client.tokens)
        client.client.tokens = bundle("newest")

    garmin_session._guard(user.id)(client, refresh)

    assert seen == [bundle("newer")]  # refreshed with the live token, not the retired one
    assert stored(session, user) == bundle("newest")


def test_an_account_unlinked_mid_refresh_is_not_recreated(session, make_user):
    user = make_user()
    client = FakeGarmin(bundle("old"))
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()
    session.delete(account)
    session.commit()

    garmin_session._guard(user.id)(client, lambda: setattr(client.client, "tokens", bundle("new")))

    assert session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).first() is None


def test_resume_routes_every_library_refresh_through_the_guard():
    received = []

    def guard(client, refresh):
        received.append((client, refresh))

    def fake_login(self, tokenstore=None):
        self.client._refresh_session()  # what login() does when the token is expiring

    with patch.object(garmin_client.Garmin, "login", fake_login):
        client = garmin_client.resume_garmin_session(bundle("old"), refresh_guard=guard)

    assert len(received) == 1
    assert received[0][0] is client
    assert callable(received[0][1])


def test_open_garmin_installs_the_guard(make_user):
    user = make_user()
    with patch.object(garmin_session, "resume_garmin_session") as resume:
        garmin_session.open_garmin(user.id, encrypt(bundle("old")))
    args, kwargs = resume.call_args
    assert args == (bundle("old"),)
    assert callable(kwargs["refresh_guard"])


def test_a_rejected_token_leaves_garmins_reason_in_the_security_log(session, make_user):
    user = make_user()
    with patch(
        "app.services.garmin_sync.open_garmin",
        side_effect=GarminAuthError("DI token refresh failed: 401"),
    ):
        with pytest.raises(GarminAuthError):
            sync_user_garmin_data(session, user.id)

    assert session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).first() is None
    event = session.exec(select(AuditEvent).where(AuditEvent.event == audit.GARMIN_REJECTED)).one()
    assert event.user_id == user.id
    assert event.detail["error"] == "DI token refresh failed: 401"
