"""readiness inputs: a personal sleep target and the effort of a manual workout

Revision ID: a6c8e0b2d4f7
Revises: f1b3d5e7a9c2
Create Date: 2026-12-15

user.sleep_target_minutes
    How much sleep a night this athlete aims for. NULL means "not chosen",
    and readers fall back to 8 hours (app.services.readiness) - so nobody
    needs a backfill and the default can change in one place. The website
    reads it (miniapp_ro, inherited by web_rw) and sets it (web_rw only),
    the same way as the other preference columns.

activity.perceived_effort
    How hard a manually entered workout felt, 1-10. Garmin's training load
    exists only for workouts the watch recorded, so without this a manual
    run counted as zero load in Fitness/Fatigue. Only manual rows set it;
    the whole table is already readable by miniapp_ro.
"""

import sqlalchemy as sa
from alembic import op

revision = "a6c8e0b2d4f7"
down_revision = "f1b3d5e7a9c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user", sa.Column("sleep_target_minutes", sa.Integer(), nullable=True))
    op.add_column("activity", sa.Column("perceived_effort", sa.Integer(), nullable=True))
    op.execute('GRANT SELECT ("sleep_target_minutes") ON TABLE "user" TO miniapp_ro')
    op.execute('GRANT UPDATE ("sleep_target_minutes") ON TABLE "user" TO web_rw')


def downgrade() -> None:
    op.execute('REVOKE UPDATE ("sleep_target_minutes") ON TABLE "user" FROM web_rw')
    op.execute('REVOKE SELECT ("sleep_target_minutes") ON TABLE "user" FROM miniapp_ro')
    op.drop_column("activity", "perceived_effort")
    op.drop_column("user", "sleep_target_minutes")
