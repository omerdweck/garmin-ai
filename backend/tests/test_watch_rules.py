"""The watch's rules and the changes it makes, without HTTP. The API itself is in test_watch.py."""

from datetime import datetime, time, timedelta
from unittest.mock import patch

import pytest
from sqlmodel import select

import app.services.coach_events as ce
from app import tasks
from app.core import clock
from app.models.calorie_entry import CalorieEntry
from app.models.chat_message import CHANNEL_WATCH
from app.models.coach_event import KIND_ANOMALY
from app.models.daily_metric import DailyMetric
from app.models.notification import Notification
from app.models.user import User
from app.models.watch_device import WatchDevice
from app.models.workout import STATUS_PLANNED, STATUS_SENT
from app.services import calorie_tracking, watch, watch_actions, watch_brief, watch_ease
from app.services import workouts as workout_service
from app.services.workout_schema import estimated_seconds, parse_workout
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401
from tests.workout_examples import EXAMPLES


def _planned(session, user_id, sport="running", status=STATUS_PLANNED):
    workout, _ = parse_workout({**EXAMPLES[sport], "date": clock.today().isoformat()})
    row = workout_service.save_workout(session, user_id, workout)
    row.status = status
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _night(session, user_id, minutes=None, score=None, days_ago=0):
    session.add(DailyMetric(user_id=user_id, date=clock.today() - timedelta(days=days_ago),
                            sleep_duration_minutes=minutes, sleep_score=score))
    session.commit()


def _snap(minutes=460, level="normal", flags=()):
    return {"date": "2026-12-25", "sleep": {"last_night_minutes": minutes},
            "verdict": {"level": level, "title": "כותרת", "advice": "עצה"},
            "flags": [{"code": c, "text": c} for c in flags]}


@pytest.mark.parametrize("snap, score, title", [
    (_snap(), 80, None),
    (_snap(level="push"), 80, None),
    (_snap(minutes=359), 80, "לילה קצר, 5:59 שעות"),
    (_snap(minutes=380, flags=["short_night"]), 80, "לילה קצר, 6:20 שעות"),  # far under their own target
    (_snap(), 55, "שינה פחות טובה, ציון 55"),
    (_snap(level="rest"), 80, "כותרת"),
    (_snap(minutes=None), None, None),
])
def test_when_the_morning_speaks(snap, score, title):
    alert = watch_brief.morning_alert(snap=snap, sleep_score=score, workout=None, min_minutes=360, min_score=60)
    assert (alert and alert["title"]) == title


def test_text_is_drawable_on_a_watch():
    got = watch_brief.plain("**שלום** 💪 ה־HRV\u200f ירד\n\n\n- [קישור](https://x.y) `קוד`")
    assert got == "שלום ה-HRV ירד\n\nקישור קוד"
    assert watch_brief.plain("fēnix — “טוב”") == 'fenix – "טוב"'
    assert len(watch_brief.plain("מילה " * 400, limit=100)) <= 101


def test_one_member_cannot_undo_anothers_meal(session, make_user):
    me, other = make_user(), make_user()
    entry = calorie_tracking.add_entry(session, other.id, 500)
    watch_actions.act(session, me.id, "undo", {"entry": entry.id})
    assert session.get(CalorieEntry, entry.id) is not None


def test_two_members_may_use_the_same_client_id(session, make_user):
    a = calorie_tracking.add_entry(session, make_user().id, 500, client_id="same-id-1")
    b = calorie_tracking.add_entry(session, make_user().id, 500, client_id="same-id-1")
    assert a.id != b.id


@pytest.mark.parametrize("sport", sorted(watch_ease.EASE_SPORTS & set(EXAMPLES)))
def test_easier_is_valid_shorter_and_done_once(sport):
    workout, _ = parse_workout(EXAMPLES[sport])
    easy = watch_ease.easier(workout)
    again, errors = parse_workout(easy.model_dump(mode="json", exclude_none=True))
    assert errors == [] and again is not None
    assert estimated_seconds(easy) <= estimated_seconds(workout)
    assert watch_ease.can_ease(workout) and not watch_ease.can_ease(easy)


def test_easing_todays_workout(session, make_user):
    me = make_user()
    row = _planned(session, me.id)
    first = watch_actions.act(session, me.id, "ease", {"workout": row.id})
    again = watch_actions.act(session, me.id, "ease", {"workout": row.id})
    session.refresh(row)
    assert first["ok"] and again == {"ok": True, "text": "האימון כבר קל"}
    assert row.name.startswith("קל: ") and row.scheduled_for == clock.today()


def test_easing_is_only_for_ones_own_workout_of_today(session, make_user):
    me, other = make_user(), make_user()
    theirs, mine = _planned(session, other.id), _planned(session, me.id)
    mine.scheduled_for = clock.today() + timedelta(days=1)
    session.add(mine)
    session.commit()
    for row in (theirs, mine):
        assert watch_actions.act(session, me.id, "ease", {"workout": row.id})["ok"] is False


def test_garmin_refusing_leaves_the_workout_as_it_was(session, make_user):
    from app.core.garmin_client import GarminRateLimitError

    me = make_user()
    row = _planned(session, me.id, status=STATUS_SENT)
    row.garmin_workout_id, row.garmin_schedule_id = 11, 22
    session.add(row)
    session.commit()
    name = row.name
    with patch.object(workout_service, "open_garmin"), \
         patch.object(workout_service, "upload_workout", side_effect=GarminRateLimitError("slow down")):
        assert watch_actions.act(session, me.id, "ease", {"workout": row.id})["ok"] is False
    session.refresh(row)
    assert row.name == name and row.garmin_workout_id == 11


def test_the_answer_is_cleaned_for_the_watch():
    with patch("app.services.coach_turn.run_coach_turn", return_value=("**כן** 💪", set())) as turn, \
         patch("app.services.chat_mirror.echo_question"), patch("app.services.chat_mirror.echo_answer") as echoed:
        assert tasks.watch_coach_turn_task(1, "שאלה") == {"ok": True, "text": "כן"}
    assert turn.call_args.kwargs["channel"] == CHANNEL_WATCH
    assert echoed.call_args.args[1] == "**כן** 💪"  # Telegram still gets the full formatting


@pytest.mark.parametrize("alerted, telegrams", [(True, 0), (False, 1)])
def test_the_phone_is_quiet_when_the_watch_already_spoke(session, make_user, monkeypatch, alerted, telegrams):
    me = make_user()
    session.add(WatchDevice(user_id=me.id, token_hash="h", name="fenix 7",
                            last_alert_on=clock.today() if alerted else clock.today() - timedelta(days=1)))
    session.commit()
    monkeypatch.setitem(ce.COMPOSERS, KIND_ANOMALY, ce.Composer(lambda s, u, e: "שים לב", uses_ai=False))
    event = ce.record_event(session, me.id, KIND_ANOMALY, "anomaly:1", {})
    with patch.object(ce, "send_telegram_message") as sent, patch.object(ce.push, "send_to_user") as pushed:
        assert ce.deliver(session, event.id) == "sent"
    assert sent.call_count == pushed.call_count == telegrams
    # Either way it is on record, so "why?" finds it.
    assert len(session.exec(select(Notification)).all()) == 1


def test_the_worker_waits_only_for_a_watch_that_asks_in_the_morning(session, make_user, monkeypatch):
    me = make_user()
    device = WatchDevice(user_id=me.id, token_hash="h", name="fenix 7")
    session.add(device)
    session.commit()
    morning = datetime.combine(clock.today(), time(8))
    now = [morning]
    monkeypatch.setattr(watch.clock, "now_local", lambda: now[0])
    assert watch.expects_morning(session, me.id) is False  # never asked
    device.last_morning_on = clock.today() - timedelta(days=1)
    session.add(device)
    session.commit()
    assert watch.expects_morning(session, me.id) is True
    now[0] = morning.replace(hour=15)
    assert watch.expects_morning(session, me.id) is False


def test_deleting_the_account_removes_its_watches(session, make_user):
    from app.services.account_lifecycle import delete_user_completely

    me = make_user()
    session.add(WatchDevice(user_id=me.id, token_hash="h", name="fenix 7"))
    session.commit()
    delete_user_completely(session, me.id)
    assert session.exec(select(WatchDevice)).all() == [] and session.exec(select(User)).all() == []
