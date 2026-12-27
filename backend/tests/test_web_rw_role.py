"""
What the public API process can and cannot touch in the database.

The grants are the last line of defence: if the website's code has a bug or
an injection, these decide what an attacker could actually do with it. So
they are checked against the real migration chain, as the role itself,
rather than trusted from reading the migration.
"""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.db.session import engine

BACKEND = Path(__file__).resolve().parent.parent


def _reset_schema():
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


@pytest.fixture(scope="module")
def migrated():
    _reset_schema()
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(config, "head")
    with engine.begin() as conn:
        conn.execute(text("""INSERT INTO "user" (id, is_active, is_admin, created_at) VALUES (1, true, false, now())"""))
    try:
        yield
    finally:
        _reset_schema()


def _as_web_rw(sql: str) -> None:
    """Runs one statement as web_rw, inside a transaction that is always rolled back."""
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text("SET LOCAL ROLE web_rw"))
            conn.execute(text(sql))
        finally:
            trans.rollback()


ALLOWED = [
    """INSERT INTO web_signup (email, password_hash, display_name, status, terms_accepted_at, requested_at)
       VALUES ('a@b.c', 'x', 'A', 'unverified', now(), now())""",
    """INSERT INTO auth_token (purpose, token_hash, user_id, created_at, expires_at)
       VALUES ('reset_password', 'h', 1, now(), now())""",
    """INSERT INTO web_session (user_id, refresh_hash, created_at, last_used_at, expires_at)
       VALUES (1, 'h', now(), now(), now())""",
    """SELECT id, email, hashed_password, is_active, terms_accepted_at FROM "user" """,
    """UPDATE "user" SET hashed_password = 'x' WHERE id = 1""",
    """UPDATE "user" SET email = 'a@b.co' WHERE id = 1""",  # completing a Telegram member's link
    # Inherited from miniapp_ro: the dashboard keeps working.
    "SELECT * FROM activity",
    "SELECT user_id, last_sync_at FROM garmin_account",
    # A member's own phones, for notifications - the one table it may delete from.
    """INSERT INTO push_subscription (user_id, endpoint, p256dh, auth, created_at)
       VALUES (1, 'https://fcm.googleapis.com/x', 'k', 'a', now())""",
    "UPDATE push_subscription SET user_id = 1",
    "DELETE FROM push_subscription WHERE user_id = 1",
    # The chat screen shows the conversation - reading only.
    "SELECT id, role, content, channel, created_at FROM chat_message WHERE user_id = 1",
    # The settings page: the member's own notification preferences.
    """SELECT daily_summary_hour, weekly_summary_day, weekly_summary_hour, notify_post_workout, notify_anomalies
       FROM "user" WHERE id = 1""",
    """UPDATE "user" SET daily_summary_hour = 7, weekly_summary_day = 0, weekly_summary_hour = 20,
       notify_post_workout = false, notify_anomalies = false WHERE id = 1""",
    # How to address the member: Garmin's value is read, only the correction is written.
    """SELECT gender_garmin, gender_choice FROM "user" WHERE id = 1""",
    """UPDATE "user" SET gender_choice = 'female' WHERE id = 1""",
    "SELECT * FROM goal_race",
    # Which planned workouts were done. Read only: the worker writes them.
    "SELECT workout_id, activity_id FROM workout_result",
    "SELECT * FROM training_program",
    "SELECT * FROM program_review",
    "INSERT INTO user_avatar (user_id, initials, updated_at) VALUES (1, 'OD', now())",
    "UPDATE user_avatar SET initials = 'AB' WHERE user_id = 1",
    # Connecting Garmin: drop a sealed token in for the worker.
    """INSERT INTO garmin_token_handoff (user_id, sealed_token, created_at) VALUES (1, 'sealed', now())""",
    # The website's calorie screen reads the tracking state.
    """SELECT daily_calorie_target, calorie_reminder_hour_1, calorie_reminder_hour_2, calorie_reminder_hour_3
       FROM "user" WHERE id = 1""",
    "SELECT calories FROM calorie_burn_override",
    # The key of the member's lock screen widget.
    "INSERT INTO widget_key (user_id, key_hash, created_at) VALUES (1, 'h', now())",
    "UPDATE widget_key SET revoked_at = now() WHERE user_id = 1",
]

FORBIDDEN = [
    "DELETE FROM workout_result",
    "UPDATE training_program SET status = 'active'",
    "UPDATE program_review SET status = 'accepted'",
    "SELECT * FROM workout_change",
    """UPDATE "user" SET gender_garmin = 'male'""",
    "INSERT INTO goal_race (user_id, name, race_date, distance_m, updated_at) VALUES (1, 'x', now(), 5000, now())",
    # A User is created only by the owner's approval, in the bot.
    """INSERT INTO "user" (is_active, is_admin, created_at) VALUES (true, true, now())""",
    """UPDATE "user" SET is_active = true""",
    """UPDATE "user" SET is_admin = true""",
    """UPDATE "user" SET telegram_chat_id = 5""",  # only the bot joins a chat to an account
    # The secrets that stay out of the public process.
    "SELECT encrypted_token FROM garmin_account",
    "UPDATE garmin_account SET encrypted_token = 'x'",
    # ...and can't read back, change or remove a token it handed over.
    "SELECT sealed_token FROM garmin_token_handoff",
    "UPDATE garmin_token_handoff SET user_id = 1",
    "DELETE FROM garmin_token_handoff",
    # The conversation is written only by the worker that runs the coach.
    """INSERT INTO chat_message (user_id, role, content, channel, created_at)
       VALUES (1, 'assistant', 'x', 'web', now())""",
    "UPDATE chat_message SET content = 'x'",
    "SELECT * FROM join_request",
    "SELECT * FROM usage_event",
    # Settings actions beyond preferences go through the worker.
    "DELETE FROM coach_note",
    "UPDATE garmin_account SET disconnected_at = now()",
    """DELETE FROM "user" WHERE id = 1""",
    # Calories, workouts and manual activities are changed by the worker.
    """UPDATE "user" SET daily_calorie_target = 2000""",
    """INSERT INTO calorie_entry (user_id, entry_date, calories, created_at) VALUES (1, now(), 300, now())""",
    "DELETE FROM calorie_entry",
    """INSERT INTO calorie_burn_override (user_id, date, calories, created_at) VALUES (1, now(), 2000, now())""",
    "UPDATE workout SET scheduled_for = now()",
    """INSERT INTO activity (user_id, source, activity_type, start_time) VALUES (1, 'manual', 'running', now())""",
    # And no deleting anything else.
    "DELETE FROM web_session",
    "DELETE FROM widget_key",
    "DELETE FROM activity",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_web_rw_can(migrated, sql):
    _as_web_rw(sql)


@pytest.mark.parametrize("sql", FORBIDDEN)
def test_web_rw_cannot(migrated, sql):
    with pytest.raises(ProgrammingError, match="permission denied"):
        _as_web_rw(sql)
