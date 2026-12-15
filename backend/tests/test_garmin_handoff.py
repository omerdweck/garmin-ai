"""
Connecting Garmin from the website: sealing, the handoff to the worker, and
the worker's half. The endpoint itself, as the website's database role, is
in test_web_auth_api.py.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.core import sealed
from app.core.config import settings
from app.core.crypto import decrypt
from app.models.garmin_account import GarminAccount
from app.models.garmin_handoff import GarminTokenHandoff
from app.services import garmin_handoff
from app.tasks import adopt_garmin_handoff_task, garmin_expired_text

TOKEN = '{"oauth1": "a", "oauth2": "b"}'


@pytest.fixture
def keys(monkeypatch):
    private, public = sealed.generate_keypair()
    monkeypatch.setattr(settings, "garmin_handoff_public_key", public)
    monkeypatch.setattr(settings, "garmin_handoff_private_key", private)
    return private, public


# --- sealing -------------------------------------------------------------------

def test_sealed_opens_only_with_its_private_key():
    private, public = sealed.generate_keypair()
    other_private, _ = sealed.generate_keypair()
    blob = sealed.seal(public, TOKEN)
    assert TOKEN not in blob
    assert sealed.open_sealed(private, blob) == TOKEN
    with pytest.raises(sealed.SealError):
        sealed.open_sealed(other_private, blob)


def test_each_seal_is_different():
    # A fresh key per message: two seals of the same token share nothing.
    _, public = sealed.generate_keypair()
    assert sealed.seal(public, TOKEN) != sealed.seal(public, TOKEN)


def test_a_changed_blob_is_refused():
    private, public = sealed.generate_keypair()
    blob = bytearray(sealed._unb64(sealed.seal(public, TOKEN)))
    blob[-1] ^= 1
    with pytest.raises(sealed.SealError):
        sealed.open_sealed(private, sealed._b64(bytes(blob)))
    with pytest.raises(sealed.SealError):
        sealed.open_sealed(private, "short")


# --- the handoff ---------------------------------------------------------------

def test_hand_off_then_adopt_stores_a_working_token(session, make_user, keys):
    user = make_user(linked=False, telegram_chat_id=None, email="web@example.com")
    garmin_handoff.hand_off(session, user.id, TOKEN, summary_hour=21)

    row = session.exec(select(GarminTokenHandoff)).one()
    assert TOKEN not in row.sealed_token

    adopted = garmin_handoff.adopt(session, user.id)
    assert adopted is not None and adopted.first_link
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()
    assert decrypt(account.encrypted_token) == TOKEN
    assert session.exec(select(GarminTokenHandoff)).all() == []  # gone once taken
    session.refresh(user)
    assert user.daily_summary_hour == 21


def test_reconnecting_replaces_the_token_and_unpauses(session, make_user, keys):
    user = make_user(daily_summary_hour=7)
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()
    account.disconnected_at = datetime.now(timezone.utc)
    session.add(account)
    session.commit()

    garmin_handoff.hand_off(session, user.id, "old", summary_hour=None)
    garmin_handoff.hand_off(session, user.id, TOKEN, summary_hour=22)
    adopted = garmin_handoff.adopt(session, user.id)

    assert adopted is not None and not adopted.first_link
    session.refresh(account)
    session.refresh(user)
    assert decrypt(account.encrypted_token) == TOKEN  # the newest wins
    assert account.disconnected_at is None
    assert user.daily_summary_hour == 7  # an existing choice is kept
    assert garmin_handoff.adopt(session, user.id) is None  # nothing left to take


def test_hand_off_refuses_without_a_key(session, make_user, monkeypatch):
    monkeypatch.setattr(settings, "garmin_handoff_public_key", "")
    user = make_user(linked=False)
    with pytest.raises(garmin_handoff.HandoffNotConfigured):
        garmin_handoff.hand_off(session, user.id, TOKEN, None)


def test_the_task_starts_the_syncs_and_tells_the_member(session, make_user, keys, monkeypatch):
    monkeypatch.setattr(settings, "admin_chat_id", 999)
    user = make_user(linked=False)
    garmin_handoff.hand_off(session, user.id, TOKEN, None)
    with (
        patch("app.tasks.sync_one_user_task.delay") as sync,
        patch("app.tasks.backfill_user_history_task.delay") as backfill,
        patch("app.services.delivery.send_telegram_message") as to_member,
        patch("app.tasks.send_telegram_message") as to_owner,
        patch("app.tasks.admin_notice_task.delay") as notice,
    ):
        adopt_garmin_handoff_task(user.id)
        adopt_garmin_handoff_task(user.id)  # a duplicate does nothing

    sync.assert_called_once_with(user.id)
    backfill.assert_called_once_with(user.id)
    assert to_member.call_args.args[0] == user.telegram_chat_id
    assert "חובר מהאתר" in to_member.call_args.args[1]
    to_owner.assert_not_called()  # never in the owner's Telegram chat
    notice.assert_called_once()  # a new member: the owner hears of it on the phone and dashboard
    assert notice.call_args.args[1] == "users"


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"telegram_chat_id": None, "email": "a@b.co"}, "לאתר"),
        ({"email": "a@b.co"}, "/start"),
        ({}, "/start"),
    ],
)
def test_the_expiry_message_points_where_the_member_is(make_user, fields, expected):
    text = garmin_expired_text(make_user(**fields))
    assert expected in text
    if "telegram_chat_id" in fields:
        assert "/start" not in text  # no bot to send it to
