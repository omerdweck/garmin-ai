"""web_rw may read and set the member's own notification preferences

Revision ID: d7a2c4e6f8b1
Revises: a9d3f5b7c2e4
Create Date: 2026-12-15

The website's settings page shows and changes when the summaries arrive and
which unprompted coach messages are on. These are plain preferences, so the
public API process writes them itself: SELECT and UPDATE on exactly these
columns of "user", nothing else. Pausing Garmin, deleting notes and deleting
the account go through the worker instead (they touch tables this role
can't change).
"""

from alembic import op

revision = "d7a2c4e6f8b1"
down_revision = "a9d3f5b7c2e4"
branch_labels = None
depends_on = None

COLUMNS = ["daily_summary_hour", "weekly_summary_day", "weekly_summary_hour", "notify_post_workout", "notify_anomalies"]


def upgrade() -> None:
    cols = ", ".join(COLUMNS)
    op.execute(f'GRANT SELECT ({cols}), UPDATE ({cols}) ON TABLE "user" TO web_rw')


def downgrade() -> None:
    cols = ", ".join(COLUMNS)
    op.execute(f'REVOKE SELECT ({cols}), UPDATE ({cols}) ON TABLE "user" FROM web_rw')
