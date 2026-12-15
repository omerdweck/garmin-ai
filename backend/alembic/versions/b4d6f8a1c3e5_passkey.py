"""passkey: website login with Face ID, a fingerprint or a security key

Revision ID: b4d6f8a1c3e5
Revises: a3c5e7f9b1d4
Create Date: 2026-12-15

Registering and using a passkey happens in the website process, so web_rw
may read the table, add a passkey, update the two columns a login changes
(sign_count, last_used_at) and delete one the member removes. It holds only
public keys: nothing here lets anyone log in.
"""

import sqlalchemy as sa
from alembic import op

revision = "b4d6f8a1c3e5"
down_revision = "a3c5e7f9b1d4"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.create_table(
        "passkey",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_passkey_user_id", "passkey", ["user_id"])
    op.create_index("ix_passkey_credential_id", "passkey", ["credential_id"], unique=True)
    op.execute(f'GRANT SELECT, INSERT, DELETE ON TABLE "passkey" TO {ROLE}')
    op.execute(f'GRANT UPDATE (sign_count, last_used_at) ON TABLE "passkey" TO {ROLE}')
    op.execute(f'GRANT USAGE ON SEQUENCE passkey_id_seq TO {ROLE}')


def downgrade() -> None:
    op.drop_index("ix_passkey_credential_id", table_name="passkey")
    op.drop_index("ix_passkey_user_id", table_name="passkey")
    op.drop_table("passkey")
