"""
A bad hour at Garmin must not cost anyone their link: only a token Garmin
really refused deletes it. The real library runs here; only its requests are
replaced, since what it calls each failure is the point.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from garminconnect.client import Client
from garminconnect.exceptions import GarminConnectConnectionError, GarminConnectTooManyRequestsError
from sqlmodel import select

from app.core.crypto import encrypt
from app.core.garmin_client import GarminAuthError, GarminRateLimitError
from app.models.garmin_account import GarminAccount
from app.services.garmin_sync import sync_user_garmin_data

TOKENS = json.dumps({"di_token": "a.b.c", "di_refresh_token": "r", "di_client_id": "c"})


@pytest.fixture
def linked(session, make_user):
    user = make_user()
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).first()
    account = account or GarminAccount(user_id=user.id)
    account.encrypted_token = encrypt(TOKENS)
    session.add(account)
    session.commit()
    return user.id


def _sync(session, user_id, answer, refresh_status=None):
    """`answer`: raised, or returned, by every read. `refresh_status`: what a renewal of the token gets."""
    def read(self, *args, **kwargs):
        if refresh_status is not None:
            self._refresh_session()
        if isinstance(answer, Exception):
            raise answer
        return answer

    post = SimpleNamespace(ok=False, status_code=refresh_status, text="")
    with (
        patch.object(Client, "connectapi", read),
        patch.object(Client, "_refresh_session", Client._refresh_session),
        patch.object(Client, "_http_post", lambda *a, **k: post),
        patch("garminconnect.time.sleep"),
    ):
        sync_user_garmin_data(session, user_id)


def _is_linked(session, user_id):
    session.expire_all()
    return session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first() is not None


@pytest.mark.parametrize("answer", [
    GarminConnectTooManyRequestsError("API Error 429"),
    GarminConnectConnectionError("API Error 500"),
    TimeoutError("timed out"),
    "<html>maintenance</html>",
], ids=["429", "500", "timeout", "not a profile"])
def test_an_outage_keeps_the_link(session, linked, answer):
    with pytest.raises(GarminRateLimitError):
        _sync(session, linked, answer)
    assert _is_linked(session, linked)


def test_a_refused_token_still_disconnects(session, linked):
    with pytest.raises(GarminAuthError):
        _sync(session, linked, GarminConnectConnectionError("API Error 401"))
    assert not _is_linked(session, linked)


@pytest.mark.parametrize("status, kept", [(503, True), (429, True), (400, False), (401, False)])
def test_a_401_counts_only_if_the_renewal_was_refused_too(session, linked, status, kept):
    with pytest.raises(GarminRateLimitError if kept else GarminAuthError):
        _sync(session, linked, GarminConnectConnectionError("API Error 401"), refresh_status=status)
    assert _is_linked(session, linked) is kept
