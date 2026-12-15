"""
Problems found by the monitoring, kept for the owner's dashboard.

Both checks - the app's (services/health.py, every 15 minutes) and the
server's (scripts/healthcheck.sh via app/ops/server_report.py, every 10) -
hand over the list of problems they see right now. sync() turns that into
incident rows: a new problem opens one, a lasting one refreshes it, one that
is gone closes it. Nothing goes to Telegram: the owner's chat is for
coaching. A critical problem also pushes to the admins' phones (the
installed website) when it opens, again every REMIND_HOURS until someone
acknowledges it, and once more when it clears.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlmodel import Session, col, delete, select

from app.models.incident import CRITICAL, WARNING, Incident
from app.models.push_subscription import PushSubscription
from app.models.server_sample import ServerSample
from app.models.user import User

logger = logging.getLogger(__name__)

REMIND_HOURS = 12
SAMPLE_DAYS = 90
RESOLVED_KEEP_DAYS = 180
TEXT_LIMIT = 500


@dataclass(frozen=True)
class Problem:
    key: str
    text: str
    severity: str = WARNING


def _naive(now: Optional[datetime]) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(timezone.utc).replace(tzinfo=None) if now.tzinfo else now


def sync(
    session: Session,
    source: str,
    problems: list[Problem],
    now: Optional[datetime] = None,
    notify: Optional[Callable[[str], object]] = None,
) -> list[str]:
    """Open, refresh and close this source's incidents. Returns the texts pushed."""
    now = _naive(now)
    open_rows = {
        row.key: row
        for row in session.exec(
            select(Incident).where(Incident.source == source, Incident.resolved_at.is_(None))
        )
    }
    to_push: list[str] = []
    for p in problems:
        text = p.text[:TEXT_LIMIT]
        row = open_rows.pop(p.key, None)
        if row is None:
            row = Incident(source=source, key=p.key[:64], severity=p.severity, text=text, opened_at=now, last_seen_at=now)
            if p.severity == CRITICAL:
                row.pushed_at = now
                to_push.append(text)
        else:
            row.last_seen_at, row.text, row.severity = now, text, p.severity
            due = row.pushed_at is None or now - row.pushed_at >= timedelta(hours=REMIND_HOURS)
            if p.severity == CRITICAL and row.acknowledged_at is None and due:
                row.pushed_at = now
                to_push.append("🔁 עדיין: " + text)
        session.add(row)
    for row in open_rows.values():
        row.resolved_at = now
        session.add(row)
        if row.pushed_at is not None:
            minutes = int((now - row.opened_at).total_seconds() // 60)
            to_push.append(f"✅ נפתר אחרי {minutes} דקות: {row.text}")
    session.commit()

    send = notify or (lambda text: push_admins(session, text))
    pushed = []
    for text in to_push:
        try:
            send(text)
            pushed.append(text)
        except Exception:  # noqa: BLE001 - the dashboard has it either way
            logger.warning("Could not push an incident to the admins", exc_info=True)
    return pushed


def admin_ids(session: Session) -> list[int]:
    return list(session.exec(select(User.id).where(User.is_admin, User.is_active)))


def push_admins(session: Session, text: str, section: str = "issues") -> int:
    """To every admin's installed website. Never Telegram. Returns how many devices took it."""
    from app.services import push

    return sum(
        push.send_to_user(session, uid, text, link={"type": "admin", "section": section}, tag=f"admin-{section}")
        for uid in admin_ids(session)
    )


def admin_subscriptions(session: Session) -> list[dict]:
    """The admins' push addresses, for the host's fallback when the app can't push (app/ops/fallback_push.py)."""
    ids = admin_ids(session)
    if not ids:
        return []
    subs = session.exec(select(PushSubscription).where(col(PushSubscription.user_id).in_(ids))).all()
    return [{"endpoint": s.endpoint, "p256dh": s.p256dh, "auth": s.auth} for s in subs]


def acknowledge(session: Session, incident_id: int, now: Optional[datetime] = None) -> bool:
    """The owner saw it: no more reminders for this occurrence."""
    row = session.get(Incident, incident_id)
    if row is None or row.resolved_at is not None or row.acknowledged_at is not None:
        return False
    row.acknowledged_at = _naive(now)
    session.add(row)
    session.commit()
    return True


def add_sample(session: Session, values: dict, now: Optional[datetime] = None) -> ServerSample:
    allowed = {k: v for k, v in values.items() if k in ServerSample.model_fields and k not in {"id", "at"}}
    sample = ServerSample(at=_naive(now), **allowed)
    session.add(sample)
    session.commit()
    return sample


def prune(session: Session, now: Optional[datetime] = None) -> None:
    now = _naive(now)
    session.exec(delete(ServerSample).where(ServerSample.at < now - timedelta(days=SAMPLE_DAYS)))
    session.exec(delete(Incident).where(Incident.resolved_at < now - timedelta(days=RESOLVED_KEEP_DAYS)))
    session.commit()
