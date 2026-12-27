"""The database keeps UTC without saying so; a person must see Israel's time."""

from datetime import datetime

from sqlmodel import select

from app.core.crypto import encrypt
from app.models.garmin_account import GarminAccount
from app.services import web_settings
from app.services.metrics_view import format_status


def test_the_last_sync_is_shown_in_israel_time(session, make_user):
    user = make_user()
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).first()
    account = account or GarminAccount(user_id=user.id, encrypted_token=encrypt("{}"))
    account.last_sync_at = datetime(2026, 12, 27, 2, 29)
    session.add(account)
    session.commit()
    session.expire_all()

    # With its offset, or the browser takes it for its own local time.
    assert web_settings.read(session, user.id)["garmin"]["last_sync_at"] == "2026-12-27T04:29:00+02:00"
    assert "27/12 04:29" in format_status(session, user)
