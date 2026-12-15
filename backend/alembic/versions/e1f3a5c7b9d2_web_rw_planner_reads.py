"""web_rw can read calorie tracking state

The website shows the calorie balance and the tracking settings. Reading them
needs the burn overrides and four more columns of "user". Read only: every
change to calories, workouts or manual activities is made by the worker.

Revision ID: e1f3a5c7b9d2
Revises: d7a2c4e6f8b1
"""

from alembic import op

revision = "e1f3a5c7b9d2"
down_revision = "d7a2c4e6f8b1"
branch_labels = None
depends_on = None

ROLE = "web_rw"
USER_COLUMNS = ["daily_calorie_target", "calorie_reminder_hour_1", "calorie_reminder_hour_2", "calorie_reminder_hour_3"]


def upgrade() -> None:
    cols = ", ".join(f'"{c}"' for c in USER_COLUMNS)
    op.execute(f'GRANT SELECT ({cols}) ON TABLE "user" TO {ROLE}')
    op.execute(f'GRANT SELECT ON TABLE "calorie_burn_override" TO {ROLE}')


def downgrade() -> None:
    cols = ", ".join(f'"{c}"' for c in USER_COLUMNS)
    op.execute(f'REVOKE SELECT ON TABLE "calorie_burn_override" FROM {ROLE}')
    op.execute(f'REVOKE SELECT ({cols}) ON TABLE "user" FROM {ROLE}')
