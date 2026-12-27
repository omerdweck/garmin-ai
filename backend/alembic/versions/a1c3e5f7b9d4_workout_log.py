"""workout_change and workout_result: what was planned, changed and done

Revision ID: a1c3e5f7b9d4
Revises: f3a5c7e9b1d4
Create Date: 2026-12-27

Both are written by the worker and the bot. The website only reads results,
to mark the week's workouts as done.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a1c3e5f7b9d4"
down_revision = "f3a5c7e9b1d4"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "workout_change",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("workout_id", sa.Integer(), sa.ForeignKey("workout.id"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("via", sa.String(), nullable=False),
        sa.Column("before", JSONB(), nullable=True),
        sa.Column("after", JSONB(), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("replaced_by", sa.Integer(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_workout_change_user_id", "workout_change", ["user_id"])
    op.create_index("ix_workout_change_workout_id", "workout_change", ["workout_id"])
    op.create_index("ix_workout_change_replaced_by", "workout_change", ["replaced_by"])

    op.create_table(
        "workout_result",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("activity_id", sa.Integer(), sa.ForeignKey("activity.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workout_id", sa.Integer(), sa.ForeignKey("workout.id"), nullable=True),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("planned", JSONB(), nullable=True),
        sa.Column("verdict", sa.String(), nullable=True),
        sa.Column("checks", JSONB(), nullable=True),
        sa.Column("rules_version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("activity_id", name="uq_workout_result_activity"),
        sa.UniqueConstraint("workout_id", name="uq_workout_result_workout"),
    )
    op.create_index("ix_workout_result_user_id", "workout_result", ["user_id"])
    op.execute(f'GRANT SELECT ON TABLE "workout_result" TO {ROLE}')


def downgrade() -> None:
    op.execute(f'REVOKE SELECT ON TABLE "workout_result" FROM {ROLE}')
    op.drop_table("workout_result")
    op.drop_table("workout_change")
