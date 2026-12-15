"""admin dashboard: who is admin, and hourly activity

Revision ID: c7e9b1d3f5a8
Revises: b4d6f8a1c3e5
Create Date: 2026-12-15

- user.is_admin finally means something: the owner (ADMIN_CHAT_ID) gets it.
  Both web processes may read that one column, so a page can show the
  admin entry and the admin routes can check it on every request.
- activity_hour: per member, hour and channel, how many requests. Written
  only by the worker (from Redis counters); the web processes get nothing
  on it, so it never leaks one member's habits to another.
"""

import sqlalchemy as sa
from alembic import op

from app.core.config import settings

revision = "c7e9b1d3f5a8"
down_revision = "b4d6f8a1c3e5"
branch_labels = None
depends_on = None

# The base role both web processes inherit (see the miniapp_readonly migration).
BASE_ROLE = "miniapp_ro"


def upgrade() -> None:
    op.create_table(
        "activity_hour",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("hour", sa.DateTime(), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("user_id", "hour", "channel", name="uq_activity_hour"),
    )
    op.create_index("ix_activity_hour_user_id", "activity_hour", ["user_id"])
    op.create_index("ix_activity_hour_hour", "activity_hour", ["hour"])

    op.execute(f'GRANT SELECT ("is_admin") ON TABLE "user" TO {BASE_ROLE}')

    # One owner, named by the same setting the bot's /admin uses. Nobody
    # else is admin, whatever the column said before.
    op.execute('UPDATE "user" SET is_admin = false')
    if settings.admin_chat_id is not None:
        op.execute(
            sa.text('UPDATE "user" SET is_admin = true WHERE telegram_chat_id = :chat').bindparams(
                chat=settings.admin_chat_id
            )
        )


def downgrade() -> None:
    op.execute(f'REVOKE SELECT ("is_admin") ON TABLE "user" FROM {BASE_ROLE}')
    op.drop_index("ix_activity_hour_hour", table_name="activity_hour")
    op.drop_index("ix_activity_hour_user_id", table_name="activity_hour")
    op.drop_table("activity_hour")
