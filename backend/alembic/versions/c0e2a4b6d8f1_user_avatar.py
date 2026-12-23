"""profile picture and initials

Revision ID: c0e2a4b6d8f1
Revises: b8d0f2a4c6e9
Create Date: 2026-12-24

user_avatar: one row per member who changed the default. Written by the
public API (web_rw) directly: it holds nothing but what the member uploaded
for themselves, and every query is scoped to the logged-in member.
"""

import sqlalchemy as sa
from alembic import op

revision = "c0e2a4b6d8f1"
down_revision = "b8d0f2a4c6e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_avatar",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), primary_key=True, autoincrement=False),
        sa.Column("image", sa.LargeBinary(), nullable=True),
        sa.Column("initials", sa.String(length=3), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.execute('GRANT SELECT ON TABLE "user_avatar" TO miniapp_ro')
    op.execute('GRANT INSERT, UPDATE ON TABLE "user_avatar" TO web_rw')


def downgrade() -> None:
    op.execute('REVOKE INSERT, UPDATE ON TABLE "user_avatar" FROM web_rw')
    op.execute('REVOKE SELECT ON TABLE "user_avatar" FROM miniapp_ro')
    op.drop_table("user_avatar")
