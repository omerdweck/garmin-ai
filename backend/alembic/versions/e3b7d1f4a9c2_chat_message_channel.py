"""chat_message.channel

Which door a coach message came through: telegram, web, or system (the
coach's unprompted messages). The conversation itself stays one per user -
the coach reads every row whatever its channel - so this exists only to show
the user where each message came from once the website shares the history.

Existing rows all came from the bot, so the server default fills them with
"telegram", which is their real value rather than a placeholder.

Revision ID: e3b7d1f4a9c2
Revises: d5e2a9c47b18
Create Date: 2026-12-15 12:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "e3b7d1f4a9c2"
down_revision: Union[str, None] = "d5e2a9c47b18"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "chat_message",
        sa.Column(
            "channel",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="telegram",
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_message", "channel")
