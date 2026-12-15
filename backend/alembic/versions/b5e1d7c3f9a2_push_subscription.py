"""push_subscription: browsers that receive phone notifications

Revision ID: b5e1d7c3f9a2
Revises: f2b8c5d1a7e3
Create Date: 2026-12-15

The website (web_rw) records and forgets a member's own devices, so it may
insert and delete here - its only DELETE anywhere. The worker, as the full
user, reads them to send, and drops the ones the push service says are gone.
"""

import sqlalchemy as sa
from alembic import op

revision = "b5e1d7c3f9a2"
down_revision = "f2b8c5d1a7e3"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "push_subscription",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("endpoint", sa.String(length=1000), nullable=False, unique=True),
        sa.Column("p256dh", sa.String(length=200), nullable=False),
        sa.Column("auth", sa.String(length=100), nullable=False),
        sa.Column("user_agent", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_sent_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_push_subscription_user_id", "push_subscription", ["user_id"])
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "push_subscription" TO {ROLE}')
    op.execute(f'GRANT USAGE ON SEQUENCE "push_subscription_id_seq" TO {ROLE}')


def downgrade() -> None:
    op.execute(f'REVOKE USAGE ON SEQUENCE "push_subscription_id_seq" FROM {ROLE}')
    op.execute(f'REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLE "push_subscription" FROM {ROLE}')
    op.drop_index("ix_push_subscription_user_id", table_name="push_subscription")
    op.drop_table("push_subscription")
