"""training_program: a goal and the weeks that lead to it

Revision ID: b4d6f8a0c2e5
Revises: b2d4f6a8c0e5
Create Date: 2026-12-27

Written by the worker and the bot. The website reads it, to show the proposal.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "b4d6f8a0c2e5"
down_revision = "b2d4f6a8c0e5"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "training_program",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("goal", JSONB(), nullable=False),
        sa.Column("outline", JSONB(), nullable=False),
        sa.Column("starting_point", JSONB(), nullable=False),
        sa.Column("template", JSONB(), nullable=False),
        sa.Column("template_volume", sa.Integer(), nullable=False),
        sa.Column("template_phase", sa.Integer(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("weeks", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_training_program_user_id", "training_program", ["user_id"])
    for status in ("proposed", "active"):
        op.create_index(
            f"uq_training_program_{status}", "training_program", ["user_id"],
            unique=True, postgresql_where=sa.text(f"status = '{status}'"),
        )
    op.execute(f'GRANT SELECT ON TABLE "training_program" TO {ROLE}')


def downgrade() -> None:
    op.execute(f'REVOKE SELECT ON TABLE "training_program" FROM {ROLE}')
    op.drop_table("training_program")
