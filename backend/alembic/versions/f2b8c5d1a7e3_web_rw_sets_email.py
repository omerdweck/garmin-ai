"""web_rw may also set user.email

Revision ID: f2b8c5d1a7e3
Revises: c4e9a7b3d2f1
Create Date: 2026-12-15

A Telegram member adding a website login to their existing account
(services/web_auth.start_link -> verify_email) gets their verified address
written to their own user row, from the public API process. So web_rw needs
UPDATE on user.email, next to the hashed_password it already has.

Still no INSERT on user and no other column: the website can complete a
login for an account that already exists, never make or approve one.
"""

from alembic import op

revision = "f2b8c5d1a7e3"
down_revision = "c4e9a7b3d2f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('GRANT UPDATE (email) ON TABLE "user" TO web_rw')


def downgrade() -> None:
    op.execute('REVOKE UPDATE (email) ON TABLE "user" FROM web_rw')
