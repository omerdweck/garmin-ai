"""web_signup, auth_token, web_session

The website's login tables - see app/models/web_auth.py. Nothing existing
changes: the bot keeps using join_request and never touches these.

Revision ID: a8d2f6c1e5b7
Revises: e3b7d1f4a9c2
Create Date: 2026-12-15 13:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "a8d2f6c1e5b7"
down_revision: Union[str, None] = "e3b7d1f4a9c2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_str = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "web_signup",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", _str(), nullable=False),
        sa.Column("password_hash", _str(), nullable=False),
        sa.Column("display_name", _str(), nullable=False),
        sa.Column("status", _str(), nullable=False),
        sa.Column("terms_accepted_at", sa.DateTime(), nullable=False),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_web_signup_email"), "web_signup", ["email"], unique=True)
    op.create_index(op.f("ix_web_signup_status"), "web_signup", ["status"], unique=False)

    op.create_table(
        "auth_token",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("purpose", _str(), nullable=False),
        sa.Column("token_hash", _str(), nullable=False),
        sa.Column("signup_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["signup_id"], ["web_signup.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_auth_token_purpose"), "auth_token", ["purpose"], unique=False)
    op.create_index(op.f("ix_auth_token_token_hash"), "auth_token", ["token_hash"], unique=True)
    op.create_index(op.f("ix_auth_token_signup_id"), "auth_token", ["signup_id"], unique=False)
    op.create_index(op.f("ix_auth_token_user_id"), "auth_token", ["user_id"], unique=False)

    op.create_table(
        "web_session",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("refresh_hash", _str(), nullable=False),
        sa.Column("previous_refresh_hash", _str(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("user_agent", _str(length=200), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_web_session_user_id"), "web_session", ["user_id"], unique=False)
    op.create_index(op.f("ix_web_session_refresh_hash"), "web_session", ["refresh_hash"], unique=True)
    op.create_index(
        op.f("ix_web_session_previous_refresh_hash"), "web_session", ["previous_refresh_hash"], unique=False
    )


def downgrade() -> None:
    op.drop_table("web_session")
    op.drop_table("auth_token")
    op.drop_table("web_signup")
