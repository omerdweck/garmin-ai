"""garmin_token_handoff: the website hands a sealed Garmin token to the worker

Revision ID: a9d3f5b7c2e4
Revises: e8c4a2f6b1d9
Create Date: 2026-12-15

web_rw gets INSERT only (plus the id sequence): it can drop a sealed token
in, but can't read it back, change it or delete it. The worker, under the
owner role, does the rest.
"""

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = "a9d3f5b7c2e4"
down_revision = "e8c4a2f6b1d9"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "garmin_token_handoff",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("sealed_token", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("summary_hour", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_garmin_token_handoff_user_id", "garmin_token_handoff", ["user_id"])
    op.execute(f'GRANT INSERT ON TABLE "garmin_token_handoff" TO {ROLE}')
    op.execute(f'GRANT USAGE ON SEQUENCE "garmin_token_handoff_id_seq" TO {ROLE}')


def downgrade() -> None:
    op.drop_index("ix_garmin_token_handoff_user_id", table_name="garmin_token_handoff")
    op.drop_table("garmin_token_handoff")
