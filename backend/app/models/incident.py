"""
A problem the monitoring found, from the app's own check (services/health.py),
the security log (incidents.suspicious_activity) or the server's check
(scripts/healthcheck.sh), shown on the owner's dashboard.

One row per occurrence: opened when the problem first appears, refreshed
while it lasts, closed when it clears. A partial unique index keeps at most
one open row per (source, key), so two checks racing can't open it twice.

severity "critical" means the owner's phone is told (and reminded every
REMIND_HOURS until acknowledged); "warning" waits on the dashboard.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Index, text
from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now

SOURCES = ("app", "server", "security")
CRITICAL = "critical"
WARNING = "warning"


class Incident(SQLModel, table=True):
    __table_args__ = (
        Index("uq_incident_open", "source", "key", unique=True, postgresql_where=text("resolved_at IS NULL")),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str = Field(max_length=16)
    key: str = Field(max_length=64)
    severity: str = Field(max_length=16)
    text: str = Field(max_length=500)
    opened_at: datetime = Field(default_factory=naive_now, index=True)
    last_seen_at: datetime = Field(default_factory=naive_now)
    resolved_at: Optional[datetime] = Field(default=None, index=True)
    acknowledged_at: Optional[datetime] = Field(default=None)
    # When the owner's phone was last told: the reminder clock.
    pushed_at: Optional[datetime] = Field(default=None)
