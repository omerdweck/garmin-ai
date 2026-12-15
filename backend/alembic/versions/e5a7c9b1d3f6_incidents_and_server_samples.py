"""incident and server_sample: monitoring on the dashboard instead of Telegram

Revision ID: e5a7c9b1d3f6
Revises: d2f4a6c8e0b3
Create Date: 2026-12-15

Both are written and read only by the worker (full role); the web roles get
nothing on them, like activity_hour.
"""

import sqlalchemy as sa
from alembic import op

revision = "e5a7c9b1d3f6"
down_revision = "d2f4a6c8e0b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "incident",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("text", sa.String(length=500), nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(), nullable=True),
        sa.Column("pushed_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_incident_opened_at", "incident", ["opened_at"])
    op.create_index("ix_incident_resolved_at", "incident", ["resolved_at"])
    op.create_index(
        "uq_incident_open", "incident", ["source", "key"], unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_table(
        "server_sample",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("load1", sa.Float(), nullable=False),
        sa.Column("cpu_count", sa.Integer(), nullable=False),
        sa.Column("mem_used_pct", sa.Float(), nullable=False),
        sa.Column("disk_used_pct", sa.Float(), nullable=False),
        sa.Column("services_up", sa.Integer(), nullable=False),
        sa.Column("services_total", sa.Integer(), nullable=False),
        sa.Column("site_ok", sa.Boolean(), nullable=False),
        sa.Column("error_lines", sa.Integer(), nullable=False),
        sa.Column("backup_age_h", sa.Float(), nullable=True),
        sa.Column("commit", sa.String(length=12), nullable=True),
    )
    op.create_index("ix_server_sample_at", "server_sample", ["at"])


def downgrade() -> None:
    op.drop_table("server_sample")
    op.drop_table("incident")
