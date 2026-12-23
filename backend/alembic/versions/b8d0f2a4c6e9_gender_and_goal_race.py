"""gender (from Garmin, with a manual correction) and a goal race

Revision ID: b8d0f2a4c6e9
Revises: a6c8e0b2d4f7
Create Date: 2026-12-23

user.gender_garmin
    What the Garmin profile says: 'male', 'female', or 'unspecified' once
    Garmin was asked and gave no usable answer (so it isn't asked again).
    Written by the worker's sync only; the public roles may read it.

user.gender_choice
    The member's own correction from the settings page: 'male', 'female' or
    'none' (neutral). NULL = follow Garmin. Written by web_rw, like the other
    preference columns.

goal_race
    The race a member trains for: one row each. Written by the worker
    (planner actions), read by the dashboard and the coach.
"""

import sqlalchemy as sa
from alembic import op

revision = "b8d0f2a4c6e9"
down_revision = "a6c8e0b2d4f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user", sa.Column("gender_garmin", sa.String(length=12), nullable=True))
    op.add_column("user", sa.Column("gender_choice", sa.String(length=12), nullable=True))
    op.execute('GRANT SELECT ("gender_garmin", "gender_choice") ON TABLE "user" TO miniapp_ro')
    op.execute('GRANT UPDATE ("gender_choice") ON TABLE "user" TO web_rw')
    op.create_table(
        "goal_race",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("race_date", sa.Date(), nullable=False),
        sa.Column("distance_m", sa.Integer(), nullable=False),
        sa.Column("target_seconds", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_goal_race_user_id", "goal_race", ["user_id"], unique=True)
    op.execute('GRANT SELECT ON TABLE "goal_race" TO miniapp_ro')


def downgrade() -> None:
    op.execute('REVOKE SELECT ON TABLE "goal_race" FROM miniapp_ro')
    op.drop_index("ix_goal_race_user_id", table_name="goal_race")
    op.drop_table("goal_race")
    op.execute('REVOKE UPDATE ("gender_choice") ON TABLE "user" FROM web_rw')
    op.execute('REVOKE SELECT ("gender_garmin", "gender_choice") ON TABLE "user" FROM miniapp_ro')
    op.drop_column("user", "gender_choice")
    op.drop_column("user", "gender_garmin")
