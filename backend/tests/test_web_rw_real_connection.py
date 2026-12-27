"""
What someone holding the website's own database password could do: a real
login as web_rw, not SET ROLE from the superuser, so nothing of the
superuser's is left in the connection. Every table is listed, so one that a
future migration opens to the website fails here until someone means it.
"""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.db.session import engine
from tests.test_web_rw_role import migrated  # noqa: F401

PASSWORD = "only-for-this-test"

# Table -> what web_rw may do to it, where it is more than reading:
# whole-table rights, or the columns it may update.
WRITES = {
    "web_signup": {"INSERT", "UPDATE"},
    "auth_token": {"INSERT", "UPDATE"},
    "web_session": {"INSERT", "UPDATE"},
    "widget_key": {"INSERT", "UPDATE"},
    "user_avatar": {"INSERT", "UPDATE"},
    "push_subscription": {"INSERT", "UPDATE", "DELETE"},
    "passkey": {"INSERT", "DELETE", "sign_count", "last_used_at"},
    "garmin_token_handoff": {"INSERT"},
    "audit_event": {"INSERT"},
    "notification": {"read_at"},
    "user": {
        "email", "hashed_password", "daily_summary_hour", "weekly_summary_day", "weekly_summary_hour",
        "notify_post_workout", "notify_anomalies", "sleep_target_minutes", "gender_choice",
    },
}

# Tables it may not read at all, and columns it may not read in the others.
UNREADABLE = {
    "activity_hour", "audit_event", "feedback", "garmin_token_handoff", "incident", "join_request",
    "server_sample", "usage_event", "alembic_version", "workout_change",
}
UNREADABLE_COLUMNS = {
    ("garmin_account", "encrypted_token"),
    ("garmin_account", "last_sync_error"),
    ("garmin_account", "watch_stale_notified_at"),
    ("user", "calorie_abandon_prompted_at"),
    ("user", "daily_message_limit"),
    ("user", "display_name"),
    ("user", "monthly_cost_limit_usd"),
    ("user", "telegram_username"),
    ("user", "training_goal"),
    ("user", "verification_token"),
    ("user", "verification_token_expires_at"),
}


@pytest.fixture(scope="module")
def web_rw(migrated):  # noqa: F811
    # Roles belong to the whole server, so the login is taken away again.
    with engine.begin() as conn:
        conn.execute(text(f"ALTER ROLE web_rw WITH LOGIN PASSWORD '{PASSWORD}'"))
    real = create_engine(
        f"postgresql+psycopg2://web_rw:{PASSWORD}@{settings.postgres_host}:{settings.postgres_port}/{settings.postgres_db}"
    )
    try:
        yield real
    finally:
        real.dispose()
        with engine.begin() as conn:
            conn.execute(text("ALTER ROLE web_rw WITH NOLOGIN PASSWORD NULL"))


def _refused(web_rw, sql):
    with web_rw.connect() as conn, pytest.raises(DBAPIError) as err:
        conn.execute(text(sql))
    return str(err.value)


def test_it_is_web_rw_with_no_special_rights(web_rw):
    with web_rw.connect() as conn:
        row = conn.execute(text(
            "SELECT session_user, current_user, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication "
            "FROM pg_roles WHERE rolname = current_user"
        )).one()
        groups = set(conn.execute(text(
            "SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
            "JOIN pg_roles me ON me.oid = m.member WHERE me.rolname = current_user"
        )).scalars())
    assert tuple(row) == ("web_rw", "web_rw", False, False, False, False, False)
    assert groups == {"miniapp_ro"}


@pytest.mark.parametrize(
    "sql",
    [
        'DELETE FROM "user"',
        'TRUNCATE "user" CASCADE',
        'UPDATE "user" SET is_admin = true',
        'UPDATE "user" SET is_active = false',
        'UPDATE "user" SET monthly_cost_limit_usd = 100',
        "INSERT INTO \"user\" (is_active, is_admin, created_at) VALUES (true, true, now())",
        "SELECT encrypted_token FROM garmin_account",
        "SELECT * FROM garmin_account",
        "SELECT sealed_token FROM garmin_token_handoff",
        "SELECT verification_token FROM \"user\"",
        "DELETE FROM audit_event",
        "UPDATE audit_event SET ip = NULL",
        "UPDATE passkey SET user_id = 1",
        "UPDATE passkey SET public_key = 'x'",
        "SET ROLE postgres",
        "ALTER ROLE web_rw SUPERUSER",
        "GRANT ALL ON \"user\" TO web_rw",
        "CREATE TABLE mine (id int)",
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "SELECT pg_read_file('/etc/passwd')",
        "COPY activity TO PROGRAM 'cat'",
        "SELECT rolpassword FROM pg_authid",
    ],
)
def test_it_cannot(web_rw, sql):
    refusal = _refused(web_rw, sql)
    assert "permission denied" in refusal or "must be" in refusal, refusal


def test_its_rights_on_every_table_are_the_listed_ones(web_rw):
    with web_rw.connect() as conn:
        tables = conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars().all()
        found = {}
        for table in tables:
            can = {
                right for right in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                if conn.execute(text("SELECT has_table_privilege(:t, :r)"), {"t": f'"{table}"', "r": right}).scalar()
            }
            if "UPDATE" not in can:
                can |= set(conn.execute(text(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
                    "AND table_name = :t AND has_column_privilege(:q, column_name, 'UPDATE')"
                ), {"t": table, "q": f'"{table}"'}).scalars())
            if can:
                found[table] = can
    assert found == WRITES


def test_what_it_cannot_read_is_the_listed_part(web_rw):
    with web_rw.connect() as conn:
        rows = conn.execute(text(
            "SELECT table_name, column_name, has_column_privilege('\"' || table_name || '\"', column_name, 'SELECT') "
            "FROM pg_catalog.pg_attribute a JOIN pg_class c ON c.oid = a.attrelid AND c.relkind = 'r' "
            "JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public' "
            "CROSS JOIN LATERAL (SELECT c.relname AS table_name, a.attname AS column_name) names "
            "WHERE a.attnum > 0 AND NOT a.attisdropped"
        )).all()
    readable, hidden = {}, {}
    for table, column, can in rows:
        (readable if can else hidden).setdefault(table, set()).add(column)
    assert set(hidden) - set(readable) == UNREADABLE
    partly = {(t, c) for t in set(hidden) & set(readable) for c in hidden[t]}
    assert partly == UNREADABLE_COLUMNS
