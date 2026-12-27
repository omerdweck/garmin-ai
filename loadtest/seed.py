"""
200 members with a year behind them. Runs in the application's own image.

The first four members are built through the application's mapping code, from
the same made-up Garmin the stub serves; the rest are copies made inside
Postgres, which takes seconds instead of half an hour. Prints progress, and
writes one website session per member for the driver.

  python seed.py <members> <days> <sessions file>
"""

import base64
import json
import sys
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel

from app import models  # noqa: F401 - registers every table
from app.core import clock
from app.core.crypto import encrypt
from app.core.security import create_web_token, hash_password
from app.db.session import engine
from app.models.activity import Activity
from app.models.athlete_profile import AthleteProfile, CoachNote
from app.models.calorie_entry import CalorieEntry
from app.models.chat_message import ChatMessage
from app.models.daily_metric import DailyMetric
from app.models.garmin_account import GarminAccount
from app.models.goal_race import GoalRace
from app.models.metric_alert import MetricBaseline
from app.models.notification import Notification
from app.models.plan_session import PlanSession
from app.models.training_plan import TrainingPlan
from app.models.usage_event import UsageEvent
from app.models.user import User
from app.models.web_auth import WebSession, naive_now
from app.models.workout import StoredWorkout
from app.services.activity_detail import build_detail
from app.services.garmin_sync import _apply_daily_metric
from app.services.records import sync_personal_records
from app.services.workout_stats import dashboard_sport

import payloads as p

MEMBERS, DAYS, SESSIONS_FILE = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
PASSWORD = "load-test-password"  # opens nothing but this stack
# How many of the newest workouts were opened, and so carry their second-by-second detail.
WITH_DETAIL = 40
started = time.time()


def say(what: str) -> None:
    print(f"[{time.time() - started:5.1f}s] {what}", flush=True)


def token_for(uid: int) -> str:
    """Looks like Garmin's token to the library: a JWT that expires in a year."""
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    access = f"{part({'alg': 'none'})}.{part({'exp': int(time.time()) + 31_536_000, 'client_id': 'load', 'uid': uid})}.x"
    return json.dumps({"di_token": access, "di_refresh_token": f"refresh-{uid}", "di_client_id": "load"})


def make_users(session: Session) -> None:
    hashed = hash_password(PASSWORD)
    now = datetime.now(timezone.utc)
    for uid in range(1, MEMBERS + 1):
        session.add(User(
            id=uid, email=f"member{uid}@example.com", hashed_password=hashed, telegram_chat_id=900_000_000 + uid,
            is_active=True, display_name=f"Member {uid}", gender_garmin="male", daily_calorie_target=2400, terms_accepted_at=now,
        ))
    session.commit()
    for uid in range(1, MEMBERS + 1):
        session.add(GarminAccount(user_id=uid, encrypted_token=encrypt(token_for(uid)), last_sync_at=now - timedelta(hours=3),
                                  watch_last_upload_at=now - timedelta(hours=4)))
    session.commit()


def fill(session: Session, uid: int) -> None:
    today = clock.today()
    for back in range(DAYS):
        day = today - timedelta(days=back)
        _apply_daily_metric(session, uid, day, {
            "summary": p.daily_summary(uid, day), "sleep": p.sleep(uid, day), "hrv": p.hrv(uid, day),
            "max_metrics": p.max_metrics(uid, day),
            "training": {"acute_load": 400, "chronic_load": 390, "training_status": "PRODUCTIVE_1", "load_balance": "BALANCED",
                         "readiness_score": 70, "readiness_level": "MODERATE", "recovery_time_minutes": 600},
        })
    session.flush()
    predictions = {r["calendarDate"]: r for r in p.race_predictions(uid, today - timedelta(days=DAYS), today)}
    for metric in session.query(DailyMetric).filter(DailyMetric.user_id == uid):
        r = predictions[metric.date.isoformat()]
        metric.race_predict_5k_seconds, metric.race_predict_10k_seconds = r["time5K"], r["time10K"]
        metric.race_predict_half_seconds, metric.race_predict_marathon_seconds = r["timeHalfMarathon"], r["timeMarathon"]
    session.commit()

    streams, laps, zones = p.activity_streams(), p.activity_laps(), p.activity_zones()
    listed = p.activities_between(uid, today - timedelta(days=DAYS), today)
    # Oldest first, so ids grow with time as they do in real use.
    for index, raw in reversed(list(enumerate(listed))):
        sport = raw["activityType"]["typeKey"]
        opened = index < WITH_DETAIL
        session.add(Activity(
            user_id=uid, garmin_activity_id=raw["activityId"], activity_name=raw["activityName"], activity_type=sport,
            start_time=datetime.fromisoformat(raw["startTimeLocal"]), duration_seconds=raw["duration"],
            distance_meters=raw["distance"], calories=raw["calories"], avg_heart_rate=raw["averageHR"],
            max_heart_rate=raw["maxHR"], steps=raw["steps"], raw_json=raw,
            exercise_sets=p.exercise_sets() if sport == "strength_training" else None,
            detail=build_detail(streams, laps, zones, dashboard_sport(sport)) if opened else None,
        ))
    session.commit()

    now = datetime.now(timezone.utc)
    long_answer = "לפי הנתונים שלך השבוע היה מאוזן. ישנת טוב, הדופק במנוחה יציב, וכדאי להמשיך עם ריצה קלה מחר. " * 6
    for i in range(300):
        session.add(ChatMessage(user_id=uid, role="assistant" if i % 2 else "user", channel="web",
                                content=long_answer if i % 2 else "איך נראה העומס שלי השבוע?", created_at=now - timedelta(hours=5 * (300 - i))))
    for i in range(250):
        session.add(Notification(user_id=uid, kind="daily_summary", text=long_answer, source_key=f"load:{i}",
                                 created_at=now - timedelta(hours=30 * (250 - i)), read_at=now if i < 247 else None))
        session.add(UsageEvent(user_id=uid, kind="chat", model="claude-sonnet-5-5", input_tokens=1500, output_tokens=350,
                               cache_write_tokens=9000, cost_usd=0.029, created_at=now - timedelta(days=2 + i)))
    for i in range(60):
        session.add(CalorieEntry(user_id=uid, entry_date=today - timedelta(days=i // 3), calories=650))
    spec = {"name": "אינטרוולים", "sport": "running", "steps": [
        {"kind": "warmup", "end": "time", "seconds": 600},
        {"kind": "repeat", "times": 5, "steps": [{"kind": "interval", "end": "distance", "meters": 1000},
                                                 {"kind": "recovery", "end": "time", "seconds": 90}]},
        {"kind": "cooldown", "end": "time", "seconds": 600}]}
    for i in range(-20, 6):
        session.add(StoredWorkout(user_id=uid, sport="running", name="אינטרוולים", spec=spec, status="planned",
                                  scheduled_for=today + timedelta(days=2 * i)))
    session.add(StoredWorkout(user_id=uid, sport="running", name="טיוטה", spec=spec, status="draft"))
    for metric, mean, std in (("avg_hrv", 55, 7), ("resting_heart_rate", 52, 3)):
        session.add(MetricBaseline(user_id=uid, metric=metric, mean=mean, std=std, samples=28,
                                   window_start=today - timedelta(days=28), window_end=today))
    session.add(GoalRace(user_id=uid, name="מרתון תל אביב", race_date=today + timedelta(days=60), distance_m=42195))
    session.add(AthleteProfile(user_id=uid, sports=["running", "strength"], experience="intermediate", training_days=["sunday", "tuesday", "thursday"]))
    for i in range(10):
        session.add(CoachNote(user_id=uid, text=f"מעדיף לרוץ בבוקר ({i})"))
    plan = TrainingPlan(user_id=uid, discipline="running", plan="שלוש ריצות בשבוע")
    session.add(plan)
    session.flush()
    for weekday in range(7):
        session.add(PlanSession(user_id=uid, plan_id=plan.id, day_of_week=weekday, title="ריצה קלה", is_rest=weekday == 6))
    session.commit()
    sync_personal_records(session, uid, p.personal_records(uid))


def copy_to_the_rest(session: Session) -> None:
    """Every row of members 1-4 again for 5-8, 9-12 ... Plan sessions follow their copied plan."""
    done = {"user", "garmin_account", "plan_session"}
    for table in SQLModel.metadata.sorted_tables:
        if table.name in done or "user_id" not in table.c or "id" not in table.c:
            continue
        if session.execute(text(f'SELECT count(*) FROM "{table.name}"')).scalar() == 0:
            continue
        columns = [c["name"] for c in inspect(engine).get_columns(table.name) if c["name"] != "id"]
        chosen = ", ".join({
            "user_id": "s.user_id + k * 4",
            "garmin_activity_id": "s.garmin_activity_id + k * 4000000",
        }.get(c, f's."{c}"') for c in columns)
        names = ", ".join(f'"{c}"' for c in columns)
        session.execute(text(
            f'INSERT INTO "{table.name}" ({names}) SELECT {chosen} FROM "{table.name}" s, generate_series(1, :last) k '
            "WHERE s.user_id <= 4 AND s.user_id + k * 4 <= :members ORDER BY k, s.id"
        ), {"last": MEMBERS // 4, "members": MEMBERS})
        session.commit()
        say(f"copied {table.name}")
    session.execute(text(
        "INSERT INTO plan_session (user_id, plan_id, day_of_week, title, is_rest) "
        "SELECT t.user_id, t.id, d, 'ריצה קלה', d = 6 FROM training_plan t, generate_series(0, 6) d WHERE t.user_id > 4"
    ))
    session.execute(text("""SELECT setval('user_id_seq', (SELECT max(id) FROM "user"))"""))
    session.commit()


def make_sessions(session: Session) -> None:
    rows = []
    for uid in range(1, MEMBERS + 1):
        row = WebSession(user_id=uid, refresh_hash=f"load-{uid}", expires_at=naive_now() + timedelta(days=30), user_agent="load")
        session.add(row)
        rows.append(row)
    session.commit()
    activities = dict(session.execute(text("SELECT user_id, max(id) FROM activity WHERE detail IS NOT NULL GROUP BY user_id")).all())
    with open(SESSIONS_FILE, "w") as out:
        json.dump({
            "password": PASSWORD,
            "members": [{"id": r.user_id, "email": f"member{r.user_id}@example.com", "access": create_web_token(r.user_id, r.id),
                         "activity": activities[r.user_id]} for r in rows],
        }, out)


with Session(engine) as session:
    make_users(session)
    say(f"{MEMBERS} members")
    for uid in range(1, p.KINDS + 1):
        fill(session, uid)
        say(f"member {uid}: {DAYS} days through the application's own code")
    copy_to_the_rest(session)
    make_sessions(session)
with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
    connection.execute(text("VACUUM ANALYZE"))
    size = connection.execute(text("SELECT pg_size_pretty(pg_database_size(current_database()))")).scalar()
    counts = {t: connection.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in ("daily_metric", "activity", "chat_message", "notification")}
say(f"done: {size}, {counts}")
