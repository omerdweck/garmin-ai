"""per-user monthly cost limit

Revision ID: b2d4f6a8c0e5
Revises: a1c3e5f7b9d4
Create Date: 2026-12-27

Replaces the daily message limit. Nullable with no default: NULL means "use
MEMBER_MONTHLY_LIMIT_USD", so a later change to it still reaches everyone without
a personal limit. 0 means "no coach access", so whoever was blocked stays
blocked. Other personal message limits have no dollar equivalent and are not
carried over.

daily_message_limit stays: the old code still reads it while a deploy migrates.
"""

import sqlalchemy as sa
from alembic import op

revision = "b2d4f6a8c0e5"
down_revision = "a1c3e5f7b9d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user", sa.Column("monthly_cost_limit_usd", sa.Float(), nullable=True))
    op.execute('UPDATE "user" SET monthly_cost_limit_usd = 0 WHERE daily_message_limit = 0')


def downgrade() -> None:
    op.drop_column("user", "monthly_cost_limit_usd")
