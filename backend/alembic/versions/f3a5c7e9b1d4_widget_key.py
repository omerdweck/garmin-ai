"""widget_key: the read-only key behind the phone's lock screen widget

The public process makes, checks and revokes keys, so web_rw gets read and
write on the table - and no DELETE, like the login tables.

Revision ID: f3a5c7e9b1d4
Revises: d3f5b7c9e1a4
Create Date: 2026-12-25
"""

import sqlalchemy as sa
from alembic import op

revision = "f3a5c7e9b1d4"
down_revision = "d3f5b7c9e1a4"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "widget_key",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_widget_key_user_id", "widget_key", ["user_id"], unique=True)
    op.create_index("ix_widget_key_key_hash", "widget_key", ["key_hash"], unique=True)
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE "widget_key" TO {ROLE}')
    op.execute(f'GRANT USAGE ON SEQUENCE "widget_key_id_seq" TO {ROLE}')


def downgrade() -> None:
    op.drop_table("widget_key")
