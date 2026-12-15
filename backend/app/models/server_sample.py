"""
One reading of the server every 10 minutes, from scripts/healthcheck.sh on
the host (through app/ops/server_report.py), for the dashboard's server
screen. Kept SAMPLE_DAYS (services/incidents.py prunes).
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel

from app.models.web_auth import naive_now


class ServerSample(SQLModel, table=True):
    __tablename__ = "server_sample"

    id: Optional[int] = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=naive_now, index=True)
    load1: float = 0.0
    cpu_count: int = 1
    mem_used_pct: float = 0.0
    disk_used_pct: float = 0.0
    services_up: int = 0
    services_total: int = 0
    site_ok: bool = True
    error_lines: int = 0
    backup_age_h: Optional[float] = None
    commit: Optional[str] = Field(default=None, max_length=12)
