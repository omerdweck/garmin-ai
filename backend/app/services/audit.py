"""
Writing and reading the security log (models/audit_event.py).

`record` never raises: a log that fails to write must not turn a successful
login or password reset into an error page. It runs in a savepoint, so a
failed insert rolls back only itself. Call it after the action's own commit.

The website's database role may only INSERT here (not read, so not even its
own rows back), which is why the insert is a plain Core statement: the ORM
would ask for the new id with RETURNING, and that needs SELECT.
So is SQLAlchemy's Core insert, which is why the statement is written out.
"""

import json
import logging
from typing import Optional

from sqlalchemy import text
from sqlmodel import Session, delete, select

from app.models.audit_event import AuditEvent, cutoff, naive_now

logger = logging.getLogger(__name__)

_INSERT = text(
    "INSERT INTO audit_event (at, event, user_id, ip, detail) "
    "VALUES (:at, :event, :user_id, :ip, CAST(:detail AS jsonb))"
)

# The events, by name. Short and stable: they are what the owner reads.
LOGIN_OK = "login"
LOGIN_FAILED = "login_failed"
LOGOUT_ALL = "logout_all"
SESSION_REUSE = "session_reuse"  # a refresh token used twice: session revoked
PASSWORD_RESET = "password_reset"
SIGNUP = "signup"
WEB_LOGIN_ADDED = "web_login_added"  # a Telegram member added a website login
WEB_LOGIN_UNDONE = "web_login_undone"  # "that wasn't me" in the bot
TELEGRAM_LINKED = "telegram_linked"  # a website member joined their Telegram
GARMIN_CONNECTED = "garmin_connected"
GARMIN_PAUSED = "garmin_paused"
GARMIN_RESUMED = "garmin_resumed"
GARMIN_REJECTED = "garmin_rejected"  # Garmin refused the stored token; account removed
ACCOUNT_DELETED = "account_deleted"
PASSKEY_ADDED = "passkey_added"
PASSKEY_REMOVED = "passkey_removed"
WIDGET_KEY_CREATED = "widget_key_created"
WIDGET_KEY_REVOKED = "widget_key_revoked"
# The owner's actions from the dashboard (user_id is the member acted on; detail.by the admin).
ADMIN_FEEDBACK_REPLY = "admin_feedback_reply"
ADMIN_LIMIT = "admin_limit"
ADMIN_DELETE = "admin_delete"
ADMIN_APPROVE = "admin_approve"
ADMIN_REJECT = "admin_reject"
# Someone who isn't an admin asked for an admin route or task.
ADMIN_DENIED = "admin_denied"

LABELS = {
    LOGIN_OK: "🔓 כניסה לאתר",
    LOGIN_FAILED: "⛔ ניסיון כניסה שנכשל",
    LOGOUT_ALL: "🚪 התנתקות מכל המכשירים",
    SESSION_REUSE: "🚨 חשד לגניבת התחברות, הסשן נסגר",
    PASSWORD_RESET: "🔑 איפוס סיסמה",
    SIGNUP: "📝 בקשת הרשמה",
    WEB_LOGIN_ADDED: "🌐 נוספה כניסה לאתר",
    WEB_LOGIN_UNDONE: "↩️ כניסה לאתר בוטלה",
    TELEGRAM_LINKED: "✈️ טלגרם חובר לחשבון",
    GARMIN_CONNECTED: "⌚ Garmin חובר",
    GARMIN_PAUSED: "⏸ סנכרון Garmin נעצר",
    GARMIN_RESUMED: "▶️ סנכרון Garmin חזר",
    GARMIN_REJECTED: "⚠️ Garmin דחה את החיבור, החשבון נותק",
    ACCOUNT_DELETED: "🗑 חשבון נמחק",
    PASSKEY_ADDED: "🔑 נוסף מפתח גישה",
    PASSKEY_REMOVED: "🔑 מפתח גישה נמחק",
    WIDGET_KEY_CREATED: "📱 נוצר מפתח לווידג'ט",
    WIDGET_KEY_REVOKED: "📱 המפתח לווידג'ט בוטל",
    ADMIN_FEEDBACK_REPLY: "🛠 המנהל ענה למשוב",
    ADMIN_LIMIT: "🛠 המנהל שינה מכסה",
    ADMIN_DELETE: "🛠 המנהל מחק משתמש",
    ADMIN_APPROVE: "🛠 המנהל אישר הצטרפות",
    ADMIN_REJECT: "🛠 המנהל דחה הצטרפות",
    ADMIN_DENIED: "⛔ ניסיון גישה לניהול בלי הרשאה",
}


def record(
    session: Session,
    event: str,
    *,
    user_id: Optional[int] = None,
    ip: Optional[str] = None,
    detail: Optional[dict] = None,
) -> None:
    try:
        with session.begin_nested():
            # Plain SQL: SQLAlchemy adds RETURNING id to an insert it builds
            # (ORM or Core, one row or many), and RETURNING needs SELECT.
            session.connection().execute(
                _INSERT,
                {
                    "at": naive_now(),
                    "event": event,
                    "user_id": user_id,
                    "ip": ip[:64] if ip else None,
                    "detail": json.dumps(detail) if detail is not None else None,
                },
            )
        session.commit()
    except Exception:  # noqa: BLE001 - see the module docstring
        logger.exception("Could not write audit event %s for user %s", event, user_id)


def recent(session: Session, limit: int = 25, user_id: Optional[int] = None) -> list[AuditEvent]:
    query = select(AuditEvent)
    if user_id is not None:
        query = query.where(AuditEvent.user_id == user_id)
    return list(session.exec(query.order_by(AuditEvent.id.desc()).limit(limit)))


def prune(session: Session) -> int:
    result = session.exec(delete(AuditEvent).where(AuditEvent.at < cutoff()))
    session.commit()
    return result.rowcount or 0
