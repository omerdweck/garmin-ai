# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The lock screen widget: a key that reads a few numbers, as web_rw, and opens nothing else.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.core import clock
from app.models.daily_metric import DailyMetric
from app.models.garmin_account import GarminAccount
from app.models.user import User
from app.models.widget_key import WidgetKey
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401


@pytest.fixture(autouse=True)
def sync():
    with patch("app.services.widget.app_sync.request_sync") as asked:
        yield asked


@pytest.fixture
def widget(client, admin_db, outbox):
    """(user id, the headers their widget sends)."""
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    key = client.post("/api/widget/key", headers=CSRF).json()["key"]
    return me, {"Authorization": f"Bearer {key}"}


def _day(admin_db, user_id, days_ago=0, **fields):
    admin_db.add(DailyMetric(user_id=user_id, date=clock.today() - timedelta(days=days_ago), **fields))
    admin_db.commit()


def _synced(admin_db, user_id, ago):
    admin_db.add(GarminAccount(user_id=user_id, encrypted_token="x", last_sync_at=clock.now_utc() - ago))
    admin_db.commit()


def test_shows_todays_numbers(client, admin_db, widget):
    me, auth = widget
    client.cookies.clear()  # from here on, only the widget's own key
    _day(admin_db, me, steps=8432, resting_heart_rate=52, sleep_duration_minutes=440, training_readiness_score=68,
         body_battery_high=90, raw_json={"summary": {"bodyBatteryMostRecentValue": 41}})
    answer = client.get("/api/widget/data", headers=auth).json()
    assert answer["numbers"] == {"steps": 8432, "resting_hr": 52, "body_battery": 41}
    assert answer["readiness"]["score"] == 68
    assert answer["readiness"]["sleep_minutes"] == 440
    assert answer["readiness"]["title"] and answer["readiness"]["advice"]


def test_before_the_morning_sync_only_resting_hr_carries_over(client, admin_db, widget):
    me, auth = widget
    _day(admin_db, me, days_ago=1, steps=12000, resting_heart_rate=50,
         raw_json={"summary": {"bodyBatteryMostRecentValue": 20}})
    assert client.get("/api/widget/data", headers=auth).json()["numbers"] == {
        "steps": None, "resting_hr": 50, "body_battery": None}


def test_a_day_garmin_sent_without_body_battery(client, admin_db, widget):
    me, auth = widget
    _day(admin_db, me, steps=10, raw_json={"summary": {}})
    assert client.get("/api/widget/data", headers=auth).json()["numbers"]["body_battery"] is None


def test_no_data_at_all(client, widget):
    answer = client.get("/api/widget/data", headers=widget[1])
    assert answer.status_code == 200
    assert answer.json()["readiness"] is None and answer.json()["synced_at"] is None


def test_another_members_numbers_stay_theirs(client, admin_db, outbox, widget):
    other = _member(client, admin_db, outbox, email="other@example.com")
    _day(admin_db, other, steps=5)
    assert client.get("/api/widget/data", headers=widget[1]).json()["numbers"]["steps"] is None


def test_the_key_opens_nothing_else(client, widget):
    client.cookies.clear()
    for path in ("/api/today", "/api/chat/history", "/api/settings", "/api/widget/key"):
        assert client.get(path, headers=widget[1]).status_code == 401, path


def test_the_websites_login_is_not_a_widget_key(client, widget):
    assert client.get("/api/widget/data").status_code == 401
    assert client.get("/api/widget/data", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_a_new_key_replaces_the_old_one(client, admin_db, widget):
    _, old = widget
    new = client.post("/api/widget/key", headers=CSRF).json()["key"]
    assert client.get("/api/widget/data", headers=old).status_code == 401
    assert client.get("/api/widget/data", headers={"Authorization": f"Bearer {new}"}).status_code == 200
    [row] = admin_db.exec(select(WidgetKey)).all()
    assert new not in row.key_hash


def test_revoking(client, widget):
    assert client.get("/api/widget/key").json() == {"active": True, "last_used_at": None}
    client.get("/api/widget/data", headers=widget[1])
    assert client.get("/api/widget/key").json()["last_used_at"].endswith("Z")
    assert client.post("/api/widget/key/revoke", headers=CSRF).json() == {"active": False, "last_used_at": None}
    assert client.get("/api/widget/data", headers=widget[1]).status_code == 401
    # And it can be turned on again.
    assert client.post("/api/widget/key", headers=CSRF).status_code == 200
    assert client.get("/api/widget/key").json()["active"] is True


def test_making_and_revoking_need_the_cross_site_header(client, widget):
    assert client.post("/api/widget/key").status_code == 403
    assert client.post("/api/widget/key/revoke").status_code == 403


def test_a_deactivated_member(client, admin_db, widget):
    user = admin_db.get(User, widget[0])
    user.is_active = False
    admin_db.add(user)
    admin_db.commit()
    assert client.get("/api/widget/data", headers=widget[1]).status_code == 403


@pytest.mark.parametrize("ago, hour, asks", [(20, 12, False), (90, 12, True), (90, 3, False)])
def test_old_data_asks_for_a_sync_but_not_at_night(client, admin_db, widget, sync, ago, hour, asks):
    me, auth = widget
    _synced(admin_db, me, timedelta(minutes=ago))
    awake = clock.now_local().replace(hour=hour)
    with patch("app.services.widget.clock.now_local", return_value=awake):
        assert client.get("/api/widget/data", headers=auth).status_code == 200
    assert sync.called is asks
