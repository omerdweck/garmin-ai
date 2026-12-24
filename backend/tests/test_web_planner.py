# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The website's training week, calorie tracking and manual workouts: read by the
public process as web_rw, changed by the worker.
"""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from sqlmodel import select

from app.core import clock
from app.core.garmin_client import GarminRateLimitError
from app.models.activity import SOURCE_MANUAL, Activity
from app.services import manual_activity as manual_service
from app.models.calorie_entry import CalorieBurnOverride, CalorieEntry
from app.models.daily_metric import DailyMetric
from app.models.user import User
from app.models.workout import STATUS_PLANNED, STATUS_REMOVED, STATUS_SENT, StoredWorkout
from app.services import web_planner
from app.services import workouts as workout_service
from app.services.workout_schema import parse_workout
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401
from tests.workout_examples import EXAMPLES


def _logged_in(client, admin_db, outbox):
    user_id = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    return user_id


def _kept(session, user_id, day: date, status=STATUS_PLANNED) -> StoredWorkout:
    workout, _ = parse_workout({**EXAMPLES["running"], "date": day.isoformat()})
    row = workout_service.save_workout(session, user_id, workout)
    row.status = status
    if status == STATUS_SENT:
        row.garmin_workout_id, row.garmin_schedule_id = 11, 22
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


# --- reading, over HTTP as web_rw --------------------------------------------------


def test_the_week_shows_what_was_done_and_planned(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    today = clock.today()
    planned = _kept(admin_db, me, today + timedelta(days=0))
    admin_db.add(Activity(user_id=me, activity_type="cycling", activity_name="רכיבה", source=SOURCE_MANUAL,
                          start_time=datetime.combine(today, datetime.min.time()) + timedelta(hours=7),
                          duration_seconds=3600, distance_meters=25000))
    admin_db.commit()

    week = client.get("/api/schedule").json()
    assert len(week["days"]) == 7 and week["offset"] == 0
    day = next(d for d in week["days"] if d["is_today"])
    assert [p["id"] for p in day["planned"]] == [planned.id]
    assert day["planned"][0]["activity"] is None
    assert day["done"][0]["sport"] == "cycling" and day["done"][0]["seconds"] == 3600
    assert day["done"][0]["km"] == 25.0 and day["done"][0]["manual"] is True
    assert len(week["pick_days"]) == web_planner.PICKABLE_DAYS


def test_a_planned_workout_that_was_done_names_its_activity(client, admin_db, outbox):
    """The phone opens the workout itself from the week, so a finished plan has to lead to it."""
    me = _logged_in(client, admin_db, outbox)
    today = clock.today()
    planned = _kept(admin_db, me, today)
    run = Activity(user_id=me, garmin_activity_id=77, activity_type="running", activity_name="ריצת בוקר",
                   start_time=datetime.combine(today, datetime.min.time()) + timedelta(hours=7),
                   duration_seconds=1800, distance_meters=5000)
    admin_db.add(run)
    admin_db.commit()

    day = next(d for d in client.get("/api/schedule").json()["days"] if d["is_today"])
    assert day["done"] == []  # shown once, as the planned one
    [item] = day["planned"]
    assert (item["id"], item["state"], item["sport"]) == (planned.id, "done", "running")
    assert (item["activity"]["id"], item["activity"]["name"], item["activity"]["seconds"]) == (run.id, "ריצת בוקר", 1800)
    assert item["activity"]["sport"] == "running" and item["activity"]["manual"] is False


def test_the_week_range_is_limited(client, admin_db, outbox):
    _logged_in(client, admin_db, outbox)
    assert client.get("/api/schedule?offset=-4").json()["can_prev"] is False
    assert client.get("/api/schedule?offset=3").status_code == 422


def test_calories_read(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    assert client.get("/api/calories").json()["tracking"] is False

    user = admin_db.get(User, me)
    user.daily_calorie_target, user.calorie_reminder_hour_1 = 2200, 20
    admin_db.add(user)
    today = clock.today()
    admin_db.add(CalorieEntry(user_id=me, entry_date=today, calories=600))
    admin_db.add(CalorieEntry(user_id=me, entry_date=today, calories=450))
    admin_db.add(CalorieEntry(user_id=me, entry_date=today - timedelta(days=1), calories=999))
    admin_db.add(DailyMetric(user_id=me, date=today - timedelta(days=2), total_calories=2500))
    admin_db.add(CalorieBurnOverride(user_id=me, date=today, calories=2700))
    admin_db.commit()

    day = client.get("/api/calories").json()
    assert (day["target"], day["consumed"], len(day["entries"])) == (2200, 1050, 2)
    assert (day["burned"], day["burn_source"]) == (2700, "manual")  # typed beats Garmin
    assert day["weekly_average"] == 2500
    assert day["reminders"] == [20]


def test_manual_choices_and_recent(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    admin_db.add(Activity(user_id=me, activity_type="running", activity_name="ריצה", source=SOURCE_MANUAL,
                          start_time=datetime.now(), duration_seconds=1800))
    admin_db.add(Activity(user_id=me, activity_type="running", activity_name="ריצה", garmin_activity_id=5,
                          start_time=datetime.now(), duration_seconds=1800))
    admin_db.commit()
    data = client.get("/api/manual").json()
    assert len(data["recent"]) == 1  # only the hand-entered one
    assert [d["offset"] for d in data["days"]] == [0, 1, 2, 3]
    assert any(t["key"] == "lap_swimming" and t["swim"] for t in data["types"])


def test_reading_needs_a_login_and_changes_need_the_header(client, admin_db, outbox):
    for path in ("/api/schedule", "/api/calories", "/api/manual"):
        assert client.get(path).status_code == 401
    _logged_in(client, admin_db, outbox)
    assert client.post("/api/planner/action", json={"action": "cal_add", "calories": 300}).status_code == 403


def test_changes_go_to_the_worker(client, admin_db, outbox):
    me = _logged_in(client, admin_db, outbox)
    job = client.post("/api/planner/action", json={"action": "cal_add", "calories": 300}, headers=CSRF)
    assert job.status_code == 200
    calls = [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == "app.tasks.web_planner_task"]
    assert calls == [[me, "cal_add", {"calories": 300}]]
    assert client.post("/api/planner/action", json={"action": "drop_table"}, headers=CSRF).status_code == 422
    assert client.post("/api/planner/action", json={"action": "manual_add", "day_offset": 9}, headers=CSRF).status_code == 422


# --- changing, in the worker ------------------------------------------------------


def test_moving_a_saved_workout(session, make_user):
    me = make_user()
    row = _kept(session, me.id, clock.today())
    to = (clock.today() + timedelta(days=3)).isoformat()
    result = web_planner.act(session, me.id, "workout_move", {"workout_id": row.id, "date": to})
    assert result["ok"], result
    session.refresh(row)
    assert row.scheduled_for.isoformat() == to and row.status == STATUS_PLANNED


def test_a_day_out_of_range_is_refused(session, make_user):
    me = make_user()
    row = _kept(session, me.id, clock.today())
    far = (clock.today() + timedelta(days=40)).isoformat()
    assert web_planner.act(session, me.id, "workout_move", {"workout_id": row.id, "date": far})["ok"] is False
    past = (clock.today() - timedelta(days=1)).isoformat()
    assert web_planner.act(session, me.id, "workout_move", {"workout_id": row.id, "date": past})["ok"] is False


def test_moving_a_workout_on_the_watch_moves_it_on_garmin(session, make_user):
    me = make_user()
    row = _kept(session, me.id, clock.today(), status=STATUS_SENT)
    to = clock.today() + timedelta(days=2)
    with patch("app.services.workouts.send_to_watch", return_value=row) as sent:
        assert web_planner.act(session, me.id, "workout_move", {"workout_id": row.id, "date": to.isoformat()})["ok"]
    assert sent.call_args.args[2:] == (row.id, to)


def test_sending_to_the_watch_and_garmin_throttling(session, make_user):
    me = make_user()
    row = _kept(session, me.id, clock.today())
    with patch("app.services.workouts.can_send_to_watch", return_value=False):
        refused = web_planner.act(session, me.id, "workout_send", {"workout_id": row.id})
    assert refused["ok"] is False and "עוד לא פתוחה" in refused["message"]
    with patch("app.services.workouts.can_send_to_watch", return_value=True):
        with patch("app.services.workouts.send_to_watch", side_effect=GarminRateLimitError("slow down")):
            result = web_planner.act(session, me.id, "workout_send", {"workout_id": row.id})
        assert result["ok"] is False and "גרמין" in result["message"]
        with patch("app.services.workouts.send_to_watch", return_value=row) as sent:
            assert web_planner.act(session, me.id, "workout_send", {"workout_id": row.id})["ok"]
    assert sent.call_args.args[3] == clock.today()


def test_deleting_a_saved_and_a_sent_workout(session, make_user):
    me = make_user()
    saved = _kept(session, me.id, clock.today())
    assert web_planner.act(session, me.id, "workout_delete", {"workout_id": saved.id})["ok"]
    session.refresh(saved)
    assert saved.status == STATUS_REMOVED

    sent = _kept(session, me.id, clock.today(), status=STATUS_SENT)
    with patch("app.services.workouts.remove_from_watch") as removed:
        assert web_planner.act(session, me.id, "workout_delete", {"workout_id": sent.id})["ok"]
    removed.assert_called_once()


def test_someone_elses_workout_is_not_touched(session, make_user):
    me, other = make_user(), make_user()
    theirs = _kept(session, other.id, clock.today())
    for action in ("workout_move", "workout_send", "workout_delete"):
        params = {"workout_id": theirs.id, "date": clock.today().isoformat()}
        assert web_planner.act(session, me.id, action, params)["ok"] is False
    session.refresh(theirs)
    assert theirs.status == STATUS_PLANNED


def test_calorie_tracking_from_start_to_stop(session, make_user):
    me = make_user()
    assert web_planner.act(session, me.id, "cal_add", {"calories": 500})["ok"] is False  # tracking is off
    assert web_planner.act(session, me.id, "cal_target", {"calories": 300})["ok"] is False  # below the minimum
    assert web_planner.act(session, me.id, "cal_target", {"calories": 2000})["ok"]
    assert web_planner.act(session, me.id, "cal_add", {"calories": 500})["ok"]
    assert web_planner.act(session, me.id, "cal_add", {"calories": 20_000})["ok"] is False
    assert web_planner.act(session, me.id, "cal_burn", {"calories": 2600})["ok"]
    assert web_planner.act(session, me.id, "cal_reminders", {"hours": [13, 20]})["ok"]
    assert web_planner.act(session, me.id, "cal_reminders", {"hours": [1, 2, 3, 4]})["ok"] is False

    session.refresh(me)
    assert (me.daily_calorie_target, me.calorie_reminder_hour_1, me.calorie_reminder_hour_2) == (2000, 13, 20)
    entry = session.exec(select(CalorieEntry).where(CalorieEntry.user_id == me.id)).one()
    assert web_planner.act(session, me.id, "cal_delete", {"entry_id": entry.id})["ok"]

    assert web_planner.act(session, me.id, "cal_target", {"calories": None})["ok"]
    session.refresh(me)
    assert me.daily_calorie_target is None and me.calorie_reminder_hour_1 is None


def test_burn_from_the_weekly_average(session, make_user):
    me = make_user(daily_calorie_target=2000)
    assert web_planner.act(session, me.id, "cal_burn_average", {})["ok"] is False  # no watch data yet
    session.add(DailyMetric(user_id=me.id, date=clock.today() - timedelta(days=1), total_calories=2400))
    session.commit()
    assert web_planner.act(session, me.id, "cal_burn_average", {})["ok"]
    override = session.exec(select(CalorieBurnOverride).where(CalorieBurnOverride.user_id == me.id)).one()
    assert override.calories == 2400


def test_someone_elses_meal_is_not_deleted(session, make_user):
    me, other = make_user(), make_user()
    theirs = CalorieEntry(user_id=other.id, entry_date=clock.today(), calories=400)
    session.add(theirs)
    session.commit()
    assert web_planner.act(session, me.id, "cal_delete", {"entry_id": theirs.id})["ok"] is False
    assert session.get(CalorieEntry, theirs.id) is not None


def test_adding_and_deleting_a_manual_workout(session, make_user):
    me = make_user()
    result = web_planner.act(session, me.id, "manual_add",
                             {"type": "lap_swimming", "day_offset": 1, "minutes": 40, "distance_m": 1500})
    assert result["ok"], result
    row = session.exec(select(Activity).where(Activity.user_id == me.id)).one()
    assert (row.source, row.activity_type, row.duration_seconds, row.distance_meters) == (SOURCE_MANUAL, "lap_swimming", 2400, 1500)
    assert row.start_time.date() == clock.today() - timedelta(days=1)
    assert row.perceived_effort == manual_service.DEFAULT_EFFORT  # not sent: moderate

    assert web_planner.act(session, me.id, "manual_delete", {"activity_id": row.id})["ok"]
    assert session.exec(select(Activity).where(Activity.user_id == me.id)).first() is None


def test_a_manual_workout_keeps_how_hard_it_was(session, make_user):
    me = make_user()
    assert web_planner.act(session, me.id, "manual_add", {"type": "running", "day_offset": 0, "minutes": 45, "effort": 9})["ok"]
    assert session.exec(select(Activity).where(Activity.user_id == me.id)).one().perceived_effort == 9
    form = web_planner.manual_recent(session, me.id)
    assert [e["value"] for e in form["efforts"]] == [v for v, _ in manual_service.EFFORT_LEVELS]


def test_manual_input_is_checked(session, make_user):
    me = make_user()
    bad = [
        {"type": "skydiving", "day_offset": 0, "minutes": 30},
        {"type": "running", "day_offset": 4, "minutes": 30},
        {"type": "running", "day_offset": 0, "minutes": 0},
        {"type": "strength_training", "day_offset": 0, "minutes": 30, "distance_m": 5000},  # no distance for strength
        {"type": "running", "day_offset": 0, "minutes": 30, "distance_m": 900_000},
        {"type": "running", "day_offset": 0, "minutes": 30, "effort": 4},  # not one of the buttons
    ]
    for params in bad:
        assert web_planner.act(session, me.id, "manual_add", params)["ok"] is False, params
    assert session.exec(select(Activity).where(Activity.user_id == me.id)).first() is None


def test_a_garmin_workout_is_not_deleted_as_manual(session, make_user, make_activity):
    me = make_user()
    synced = make_activity(me, garmin_activity_id=77)
    assert web_planner.act(session, me.id, "manual_delete", {"activity_id": synced.id})["ok"] is False
    assert session.get(Activity, synced.id) is not None


def test_an_inactive_member_changes_nothing(session, make_user):
    me = make_user(is_active=False, daily_calorie_target=2000)
    assert web_planner.act(session, me.id, "cal_add", {"calories": 300})["ok"] is False
    assert session.exec(select(CalorieEntry)).first() is None


# --- workout files ----------------------------------------------------------------


def _kept_cycling(session, user_id) -> StoredWorkout:
    workout, _ = parse_workout({**EXAMPLES["cycling"], "date": clock.today().isoformat()})
    row = workout_service.save_workout(session, user_id, workout)
    row.status = STATUS_PLANNED
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_a_trainer_file_is_written_in_the_worker(session, make_user):
    import base64

    me = make_user()
    ride = _kept_cycling(session, me.id)
    result = web_planner.act(session, me.id, "workout_file", {"workout_id": ride.id, "format": "zwo"})
    assert result["ok"], result
    assert result["file"]["name"].endswith(".zwo")
    assert b"<workout_file>" in base64.b64decode(result["file"]["data"])


def test_a_fit_file_comes_from_garmin(session, make_user):
    me = make_user()
    row = _kept(session, me.id, clock.today())
    with patch("app.services.workouts.fit_file", return_value=("Run.fit", b"\x0e\x10fit")) as fit:
        result = web_planner.act(session, me.id, "workout_file", {"workout_id": row.id, "format": "fit"})
    assert result["ok"] and result["file"]["name"] == "Run.fit"
    assert fit.call_args.args[2] == row.id
    with patch("app.services.workouts.fit_file", side_effect=GarminRateLimitError("slow")):
        assert web_planner.act(session, me.id, "workout_file", {"workout_id": row.id, "format": "fit"})["ok"] is False


def test_no_file_of_someone_elses_workout(session, make_user):
    me, other = make_user(), make_user()
    theirs = _kept_cycling(session, other.id)
    for fmt in ("zwo", "fit", "exe"):
        result = web_planner.act(session, me.id, "workout_file", {"workout_id": theirs.id, "format": fmt})
        assert result["ok"] is False and "file" not in result
