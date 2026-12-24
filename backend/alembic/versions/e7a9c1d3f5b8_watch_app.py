"""watch app: linked watches, and an id that stops a meal being logged twice

The public process links, lists and revokes watches, so web_rw gets read and
write on watch_device - and no DELETE, like the login tables. It still can't
write calorie entries; those go through the worker.

Revision ID: e7a9c1d3f5b8
Revises: d3f5b7c9e1a4
Create Date: 2026-12-25
"""

import sqlalchemy as sa
from alembic import op

revision = "e7a9c1d3f5b8"
down_revision = "d3f5b7c9e1a4"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "watch_device",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_morning_on", sa.Date(), nullable=True),
        sa.Column("last_alert_on", sa.Date(), nullable=True),
    )
    op.create_index("ix_watch_device_user_id", "watch_device", ["user_id"])
    op.create_index("ix_watch_device_token_hash", "watch_device", ["token_hash"], unique=True)
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE "watch_device" TO {ROLE}')
    op.execute(f'GRANT USAGE ON SEQUENCE "watch_device_id_seq" TO {ROLE}')

    op.add_column("calorie_entry", sa.Column("client_id", sa.String(length=40), nullable=True))
    op.create_unique_constraint("uq_calorie_entry_client", "calorie_entry", ["user_id", "client_id"])


def downgrade() -> None:
    op.drop_constraint("uq_calorie_entry_client", "calorie_entry", type_="unique")
    op.drop_column("calorie_entry", "client_id")
    op.drop_table("watch_device")
