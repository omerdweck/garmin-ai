"""web_rw may read the coach conversation

Revision ID: e8c4a2f6b1d9
Revises: b5e1d7c3f9a2
Create Date: 2026-12-15

The website's chat screen shows the conversation, Telegram's part included.
Reading only: every new message is written by the worker that runs the coach
(the website process holds no Anthropic key), so the website can never put
words in either side's mouth.
"""

from alembic import op

revision = "e8c4a2f6b1d9"
down_revision = "b5e1d7c3f9a2"
branch_labels = None
depends_on = None

ROLE = "web_rw"


def upgrade() -> None:
    op.execute(f'GRANT SELECT ON TABLE "chat_message" TO {ROLE}')


def downgrade() -> None:
    op.execute(f'REVOKE SELECT ON TABLE "chat_message" FROM {ROLE}')
