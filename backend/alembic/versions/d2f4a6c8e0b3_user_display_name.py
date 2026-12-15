"""user.display_name and telegram_username: members by name in the dashboard

Revision ID: d2f4a6c8e0b3
Revises: c7e9b1d3f5a8
Create Date: 2026-12-15

Filled now from what is already stored: the name chosen on the website,
else the name and @username Telegram gave with the join request. From here
on the bot keeps the Telegram ones current (services/activity.py). The web
roles get nothing on these columns: only the worker's reports read them.
"""

import sqlalchemy as sa
from alembic import op

revision = "d2f4a6c8e0b3"
down_revision = "c7e9b1d3f5a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user", sa.Column("display_name", sa.String(length=80), nullable=True))
    op.add_column("user", sa.Column("telegram_username", sa.String(length=64), nullable=True))
    op.execute(
        """
        UPDATE "user" u SET telegram_username = left(j.telegram_username, 64),
                            display_name = left(j.display_name, 80)
        FROM join_request j WHERE j.telegram_chat_id = u.telegram_chat_id
        """
    )
    # The website name wins: it is the one the member typed for us.
    op.execute(
        """
        UPDATE "user" u SET display_name = left(s.display_name, 80)
        FROM web_signup s WHERE s.user_id = u.id AND s.display_name <> ''
        """
    )


def downgrade() -> None:
    op.drop_column("user", "telegram_username")
    op.drop_column("user", "display_name")
