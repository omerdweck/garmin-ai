"""
Shared test setup.

The environment is filled in *before* anything from `app` is imported:
`app.core.config.settings` and the DB engine are built at import time, so
an env var set afterwards would simply be ignored.

Every test gets an empty schema and leaves nothing behind. The tables are
created from the SQLModel metadata (not by running Alembic) because the
tests check what the code does, not the migration history - and it keeps
each test independent of the order the others ran in.
"""

import os

# setdefault, not assignment: docker compose and CI pass their own values
# (host, port), and those must win. These defaults are for a bare `pytest`.
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PORT", "5432")
os.environ.setdefault("POSTGRES_USER", "postgres")
os.environ.setdefault("POSTGRES_PASSWORD", "test")
os.environ.setdefault("POSTGRES_DB", "garmin_test")
os.environ.setdefault("REDIS_HOST", "localhost")
os.environ.setdefault("REDIS_PORT", "6379")

# Under `pytest -n 4` every worker is a separate process, and a test empties the
# whole database: each worker gets a database and a Redis number of its own.
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")  # "gw0", "gw1", ... or not set
if WORKER:
    os.environ["POSTGRES_DB"] = f"garmin_{WORKER}_test"
    os.environ["REDIS_DB"] = str(int(WORKER.removeprefix("gw")) + 1)

# Dummy secrets. Real ones must never be needed to run the tests - a test
# that only passes with the production key is a test nobody else can run.
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("FERNET_KEY", "-KsPbgqFFBtshsrKRvGker143w1spbSDASFGp0dRV0E=")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "000000:test-token")
os.environ["ANTHROPIC_API_KEY"] = ""  # no test may reach the real API

# No PGTZ here on purpose: app/db/session.py pins every connection to UTC
# itself, and test_clock.py checks that it does. Setting it here as well
# would hide a regression in exactly the thing being tested.
os.environ.pop("PGTZ", None)

from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlmodel import Session, SQLModel  # noqa: E402

import app.models  # noqa: E402,F401  - registers every table on the metadata
from app.core.config import settings  # noqa: E402
from app.db.session import engine  # noqa: E402
from app.models.activity import Activity  # noqa: E402
from app.models.garmin_account import GarminAccount  # noqa: E402
from app.models.user import User  # noqa: E402

# The guard that matters most in this file. Every test ends with drop_all,
# so pointed at the real database the suite would erase everyone's data.
# Refusing anything not named *_test makes that mistake impossible rather
# than merely unlikely.
if not settings.postgres_db.endswith("_test"):
    raise RuntimeError(
        f"Refusing to run tests against database '{settings.postgres_db}'. "
        "The test database name must end with '_test'."
    )


def _create_worker_database() -> None:
    """This worker's own database, on a server that already has the app's roles.

    Roles belong to the whole server, not to one database. On a new server the
    workers would all run the migrations that create them at the same moment
    and collide, so the first worker runs the chain while the others wait.
    """
    server = create_engine(settings.database_url.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(1)"))  # released when the connection closes
        if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": settings.postgres_db}):
            conn.execute(text(f'CREATE DATABASE "{settings.postgres_db}" TEMPLATE template0'))
        if not conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = 'web_rw'")):
            backend = Path(__file__).resolve().parent.parent
            config = Config(str(backend / "alembic.ini"))
            config.set_main_option("script_location", str(backend / "alembic"))
            command.upgrade(config, "head")
            with engine.begin() as own:
                own.execute(text("DROP SCHEMA public CASCADE"))
                own.execute(text("CREATE SCHEMA public"))
        conn.invalidate()  # really closes it, so the lock is not kept in the pool
    server.dispose()


if WORKER:
    _create_worker_database()


@pytest.fixture
def session():
    SQLModel.metadata.drop_all(engine)  # leftovers from an interrupted run
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    SQLModel.metadata.drop_all(engine)


_next_chat_id = iter(range(100_000, 200_000))


@pytest.fixture
def make_user(session):
    """Factory: a fully onboarded user (terms accepted), optionally linked."""

    def _make(linked: bool = True, **fields) -> User:
        # setdefault, so a test can override any of these - including
        # telegram_chat_id=None for a user who only uses the website.
        fields.setdefault("telegram_chat_id", next(_next_chat_id))
        fields.setdefault("is_active", True)
        fields.setdefault("terms_accepted_at", datetime.now(timezone.utc))
        user = User(**fields)
        session.add(user)
        session.commit()
        session.refresh(user)
        if linked:
            session.add(GarminAccount(user_id=user.id, encrypted_token="not-a-real-token"))
            session.commit()
        return user

    return _make


@pytest.fixture
def make_activity(session):
    def _make(user: User, **fields) -> Activity:
        defaults = {
            "activity_name": "ריצה",
            "activity_type": "running",
            "start_time": datetime.now(timezone.utc),
            "duration_seconds": 1800.0,
            "distance_meters": 5000.0,
        }
        activity = Activity(user_id=user.id, **{**defaults, **fields})
        session.add(activity)
        session.commit()
        session.refresh(activity)
        return activity

    return _make
