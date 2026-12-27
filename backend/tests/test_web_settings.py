# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The website's settings page: preferences written by the public process as
web_rw, and the actions (notes, pausing Garmin, deleting the account) that
it hands to the worker.
"""

from datetime import datetime, timezone
from unittest.mock import patch

from sqlmodel import select

from app.models.athlete_profile import CoachNote
from app.models.garmin_account import GarminAccount
from app.models.user import User
from app.services import web_settings
from tests.test_web_auth_api import CSRF, PASSWORD, _login, _member, admin_db, client, migrated, outbox  # noqa: F401


def _jobs(outbox, task):
    return [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == task]


def _logged_in(client, admin_db, outbox):
    user_id = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    return user_id


# --- preferences, over HTTP as web_rw ----------------------------------------------


def test_settings_read_and_change(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    first = client.get("/api/settings").json()
    assert first["telegram_linked"] is False
    assert first["garmin"] == {"linked": False, "paused": False, "last_sync_at": None}

    changed = client.put(
        "/api/settings",
        json={"daily_summary_hour": 7, "weekly_summary_day": 0, "weekly_summary_hour": 20, "notify_anomalies": False},
        headers=CSRF,
    ).json()
    assert (changed["daily_summary_hour"], changed["weekly_summary_day"], changed["weekly_summary_hour"]) == (7, 0, 20)
    assert changed["notify_anomalies"] is False
    assert changed["notify_post_workout"] is True  # not sent, so left alone

    off = client.put("/api/settings", json={"daily_summary_hour": None}, headers=CSRF).json()
    assert off["daily_summary_hour"] is None
    assert off["weekly_summary_day"] == 0  # untouched


def test_a_weekly_day_without_an_hour_turns_it_off(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    client.put("/api/settings", json={"weekly_summary_day": 3, "weekly_summary_hour": 19}, headers=CSRF)
    half = client.put("/api/settings", json={"weekly_summary_day": 4}, headers=CSRF).json()
    assert (half["weekly_summary_day"], half["weekly_summary_hour"]) == (None, None)


def test_out_of_range_values_are_refused(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    assert client.put("/api/settings", json={"daily_summary_hour": 24}, headers=CSRF).status_code == 422
    assert client.put("/api/settings", json={"weekly_summary_day": 7}, headers=CSRF).status_code == 422


def test_the_sleep_target_defaults_to_8_hours_and_can_change(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    assert client.get("/api/settings").json()["sleep_target_minutes"] == 480
    # Written as web_rw: this also proves the column grant in the migration.
    changed = client.put("/api/settings", json={"sleep_target_minutes": 420}, headers=CSRF).json()
    assert changed["sleep_target_minutes"] == 420
    assert client.put("/api/settings", json={"sleep_target_minutes": 120}, headers=CSRF).status_code == 422
    assert client.put("/api/settings", json={"sleep_target_minutes": 900}, headers=CSRF).status_code == 422


def test_settings_need_a_login_and_the_header(client, admin_db, outbox):
    assert client.get("/api/settings").status_code == 401
    _logged_in(client, admin_db, outbox)
    assert client.put("/api/settings", json={"daily_summary_hour": 8}).status_code == 403


def test_the_profile_shows_only_my_notes(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    other = User(is_active=True, created_at=datetime.now(timezone.utc))
    admin_db.add(other)
    admin_db.commit()
    admin_db.add(CoachNote(user_id=me, text="ברך שמאל רגישה"))
    admin_db.add(CoachNote(user_id=other.id, text="של מישהו אחר"))
    admin_db.commit()
    notes = client.get("/api/settings/profile").json()["notes"]
    assert [n["text"] for n in notes] == ["ברך שמאל רגישה"]


# --- actions are queued, never done here -------------------------------------------


def test_actions_go_to_the_worker(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    assert client.post("/api/settings/action", json={"action": "delete_note", "note_id": 5}, headers=CSRF).status_code == 200
    assert client.post("/api/settings/action", json={"action": "pause_garmin"}, headers=CSRF).status_code == 200
    assert _jobs(outbox, "app.tasks.web_account_task") == [[me, "delete_note", 5], [me, "pause_garmin", None]]


def test_the_quota_is_read_by_the_worker_for_myself_only(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    assert "job" in client.get("/api/settings/usage?user_id=999").json()
    assert _jobs(outbox, "app.tasks.member_usage_task") == [[me]]


def test_unknown_or_incomplete_actions_are_refused(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    assert client.post("/api/settings/action", json={"action": "delete_account"}, headers=CSRF).status_code == 422
    assert client.post("/api/settings/action", json={"action": "delete_note"}, headers=CSRF).status_code == 422


def test_deleting_the_account_needs_the_password_and_the_word(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    wrong_word = client.post("/api/settings/delete", json={"password": PASSWORD, "confirm": "כן"}, headers=CSRF)
    wrong_password = client.post("/api/settings/delete", json={"password": "nope", "confirm": "מחק"}, headers=CSRF)
    assert (wrong_word.status_code, wrong_word.json()["detail"]) == (400, "confirm")
    assert (wrong_password.status_code, wrong_password.json()["detail"]) == (400, "password")
    assert _jobs(outbox, "app.tasks.web_account_task") == []

    ok = client.post("/api/settings/delete", json={"password": PASSWORD, "confirm": "מחק"}, headers=CSRF)
    assert ok.status_code == 200
    assert _jobs(outbox, "app.tasks.web_account_task") == [[me, "delete_account", None]]


# --- the worker's side -------------------------------------------------------------


def _account(session, user):
    """make_user links Garmin by default; this is that account."""
    return session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).one()


def test_a_note_of_someone_else_is_not_deleted(session, make_user):
    me, other = make_user(), make_user()
    theirs = CoachNote(user_id=other.id, text="שלו")
    session.add(theirs)
    session.commit()
    result = web_settings.act(session, me.id, "delete_note", theirs.id)
    assert result["ok"] is False
    assert session.get(CoachNote, theirs.id) is not None


def test_pause_and_resume_garmin(session, make_user):
    me = make_user()
    account = _account(session, me)
    with patch("app.services.web_settings._send") as told, patch("app.celery_app.celery_app.send_task") as queued:
        assert web_settings.act(session, me.id, "pause_garmin")["ok"]
        session.refresh(account)
        assert account.disconnected_at is not None
        assert told.call_args.args[0] == me.telegram_chat_id  # the bot hears about it

        assert web_settings.act(session, me.id, "resume_garmin")["ok"]
        session.refresh(account)
        assert account.disconnected_at is None
        assert queued.call_args.args[0] == "app.tasks.sync_one_user_task"


def test_deleting_from_the_website_clears_the_bot_menu(session, make_user):
    me = make_user()
    chat_id, user_id = me.telegram_chat_id, me.id
    session.add(CoachNote(user_id=user_id, text="x"))
    session.commit()
    with patch("app.services.web_settings._send") as told:
        assert web_settings.act(session, user_id, "delete_account")["ok"]
    session.expire_all()
    assert session.get(User, user_id) is None
    assert session.exec(select(CoachNote).where(CoachNote.user_id == user_id)).first() is None
    assert told.call_args.args[0] == chat_id


def test_a_website_only_member_is_deleted_without_telegram(session, make_user):
    me = make_user(telegram_chat_id=None)
    with patch("app.services.web_settings._send") as told:
        assert web_settings.act(session, me.id, "delete_account")["ok"]
    told.assert_not_called()


def test_telegram_being_down_does_not_fail_the_pause(session, make_user):
    me = make_user()
    _account(session, me)
    with patch("app.core.telegram_client.send_telegram_message", side_effect=RuntimeError("down")):
        assert web_settings.act(session, me.id, "pause_garmin")["ok"]
