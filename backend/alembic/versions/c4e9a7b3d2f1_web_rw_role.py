"""web_rw database role

The public API process (app/webapp.py) has run as miniapp_ro: read-only, and
blind to passwords, Garmin tokens and coach conversations. Website login
needs that process to write a little - a signup, a one-time link, a session,
a new password - so it moves to this role, which is miniapp_ro plus exactly
those writes and nothing else:

  - Everything miniapp_ro can do, inherited rather than copied, so a grant
    added to miniapp_ro later applies here too.
  - web_signup, auth_token, web_session: read and write. They exist only
    for website login.
  - user: also read email, hashed_password and terms_accepted_at (login
    needs them), and update hashed_password (password reset). No INSERT:
    a User is created only when the owner approves, in the bot's process.
  - Still nothing on garmin_account.encrypted_token, chat_message,
    join_request or usage_event.

Like miniapp_ro, the role is created without a password and cannot log in
until one is set once on the server, matching WEB_DB_PASSWORD in .env:
    ALTER ROLE web_rw WITH LOGIN PASSWORD '...';

Revision ID: c4e9a7b3d2f1
Revises: a8d2f6c1e5b7
Create Date: 2026-12-15 13:30:00
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c4e9a7b3d2f1"
down_revision: Union[str, None] = "a8d2f6c1e5b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLE = "web_rw"
BASE_ROLE = "miniapp_ro"

LOGIN_TABLES = ["web_signup", "auth_token", "web_session"]
USER_READ_COLUMNS = ["email", "hashed_password", "terms_accepted_at"]
USER_WRITE_COLUMNS = ["hashed_password"]


def upgrade() -> None:
    # Roles belong to the whole server; see the miniapp_readonly migration.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}') THEN
                CREATE ROLE {ROLE} NOLOGIN;
            END IF;
        END
        $$;
        """
    )
    op.execute(f"GRANT {BASE_ROLE} TO {ROLE}")
    for table in LOGIN_TABLES:
        op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE "{table}" TO {ROLE}')
        # INSERT draws the next id from the table's sequence.
        op.execute(f'GRANT USAGE ON SEQUENCE "{table}_id_seq" TO {ROLE}')
    read_cols = ", ".join(f'"{c}"' for c in USER_READ_COLUMNS)
    write_cols = ", ".join(f'"{c}"' for c in USER_WRITE_COLUMNS)
    op.execute(f'GRANT SELECT ({read_cols}) ON TABLE "user" TO {ROLE}')
    op.execute(f'GRANT UPDATE ({write_cols}) ON TABLE "user" TO {ROLE}')


def downgrade() -> None:
    read_cols = ", ".join(f'"{c}"' for c in USER_READ_COLUMNS)
    write_cols = ", ".join(f'"{c}"' for c in USER_WRITE_COLUMNS)
    op.execute(f'REVOKE UPDATE ({write_cols}) ON TABLE "user" FROM {ROLE}')
    op.execute(f'REVOKE SELECT ({read_cols}) ON TABLE "user" FROM {ROLE}')
    for table in LOGIN_TABLES:
        op.execute(f'REVOKE USAGE ON SEQUENCE "{table}_id_seq" FROM {ROLE}')
        op.execute(f'REVOKE SELECT, INSERT, UPDATE ON TABLE "{table}" FROM {ROLE}')
    op.execute(f"REVOKE {BASE_ROLE} FROM {ROLE}")
    # The role itself stays, for the same reason as miniapp_ro's.
