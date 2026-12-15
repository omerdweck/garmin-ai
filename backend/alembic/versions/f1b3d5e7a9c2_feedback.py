"""feedback: members' feedback and ideas for the owner, with the owner's reply

Revision ID: f1b3d5e7a9c2
Revises: e5a7c9b1d3f6
Create Date: 2026-12-15

Written by the bot and the worker (full role); the web roles get nothing on
it. A member's rows go with the account (account_lifecycle finds every
table with a user_id).
"""

import sqlalchemy as sa
from alembic import op

revision = "f1b3d5e7a9c2"
down_revision = "e5a7c9b1d3f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("channel", sa.String(length=8), nullable=False),
        sa.Column("category", sa.String(length=8), nullable=False),
        sa.Column("text", sa.String(length=2000), nullable=False),
        sa.Column("context", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False, server_default="new"),
        sa.Column("admin_reply", sa.String(length=2000), nullable=True),
        sa.Column("replied_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_feedback_user_id", "feedback", ["user_id"])
    op.create_index("ix_feedback_created_at", "feedback", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_feedback_created_at", table_name="feedback")
    op.drop_index("ix_feedback_user_id", table_name="feedback")
    op.drop_table("feedback")
