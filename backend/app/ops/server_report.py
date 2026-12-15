"""
The server check's report into the app: scripts/healthcheck.sh runs this in
the worker container every 10 minutes and pipes one JSON object to stdin:

  {"sample": {"load1": 0.4, "cpu_count": 2, ...},
   "problems": [{"key": "disk", "severity": "warning", "text": "..."}]}

It stores the sample, opens/refreshes/closes the "server" incidents (which
pushes critical ones to the admins' phones), and prints the admins' push
addresses as JSON for the host to keep: if the app later can't be reached,
the host still has somewhere to send its one fallback notice
(app/ops/fallback_push.py).

  docker compose exec -T worker python -m app.ops.server_report < report.json
"""

import json
import sys

from sqlmodel import Session

from app.db.session import engine
from app.models.incident import CRITICAL, WARNING
from app.services import admin_reports, incidents


def main() -> int:
    report = json.load(sys.stdin)
    problems = [
        incidents.Problem(
            key=str(p["key"])[:64],
            text=str(p["text"]),
            severity=CRITICAL if p.get("severity") == CRITICAL else WARNING,
        )
        for p in report.get("problems", [])
    ]
    with Session(engine) as session:
        incidents.add_sample(session, report.get("sample") or {})
        incidents.sync(session, "server", problems)
        subs = incidents.admin_subscriptions(session)
    admin_reports.forget("issues", "server")
    json.dump({"subs": subs}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
