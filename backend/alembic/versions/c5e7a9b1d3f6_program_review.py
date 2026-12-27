"""program_review: Saturday's decision about the week ahead

Revision ID: c5e7a9b1d3f6
Revises: b4d6f8a0c2e5
Create Date: 2026-12-27

Written by the worker and the bot. The website reads it, to show the proposal.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "c5e7a9b1d3f6"
down_revision = "b4d6f8a0c2e5"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "program_review",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("program_id", sa.Integer(), sa.ForeignKey("training_program.id"), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("signals", JSONB(), nullable=False),
        sa.Column("before", JSONB(), nullable=False),
        sa.Column("after", JSONB(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("lasting", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("answered_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("program_id", "week_start", name="uq_program_review_week"),
    )
    op.create_index("ix_program_review_user_id", "program_review", ["user_id"])
    op.create_index("ix_program_review_program_id", "program_review", ["program_id"])
    op.execute(f'GRANT SELECT ON TABLE "program_review" TO {ROLE}')


def downgrade() -> None:
    op.execute(f'REVOKE SELECT ON TABLE "program_review" FROM {ROLE}')
    op.drop_table("program_review")
