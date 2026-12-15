"""audit_event: the security log

Revision ID: a3c5e7f9b1d4
Revises: e1f3a5c7b9d2
Create Date: 2026-12-15

The website (web_rw) records logins, resets and linking as they happen, so it
may INSERT - and nothing else. It cannot read the log back, change it or
delete from it: someone who took over the website process could not read who
logs in from where, nor erase their own tracks. The bot reads it (the owner's
/audit) and the worker prunes it, both as the full user.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a3c5e7f9b1d4"
down_revision = "e1f3a5c7b9d2"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "audit_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("event", sa.String(length=40), nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("detail", JSONB(), nullable=True),
    )
    op.create_index("ix_audit_event_at", "audit_event", ["at"])
    op.create_index("ix_audit_event_user_id", "audit_event", ["user_id"])
    op.create_index("ix_audit_event_event", "audit_event", ["event"])
    op.execute(f'GRANT INSERT ON TABLE "audit_event" TO {ROLE}')
    op.execute(f'GRANT USAGE ON SEQUENCE "audit_event_id_seq" TO {ROLE}')


def downgrade() -> None:
    op.execute(f'REVOKE USAGE ON SEQUENCE "audit_event_id_seq" FROM {ROLE}')
    op.execute(f'REVOKE INSERT ON TABLE "audit_event" FROM {ROLE}')
    op.drop_table("audit_event")
