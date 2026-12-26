# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The owner's dashboard, stage B: problems become incidents on the dashboard
(never Telegram), critical ones reach the admins' phones, the server's
readings are kept, and the host's fallback works without the database.
"""

import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.incident import CRITICAL, WARNING, Incident
from app.models.push_subscription import PushSubscription
from app.models.server_sample import ServerSample
from app.models.user import User
from app.services import admin_reports, incidents, push
from app.services.incidents import Problem
from app.services.sync_lock import _redis
from tests.test_web_auth_api import CSRF, _login, _member, admin_db, client, migrated, outbox  # noqa: F401

NOW = datetime(2026, 12, 15, 10, 0)


@pytest.fixture(autouse=True)
def clean_redis():
    def wipe():
        for pattern in ("admin-report:*", "ratelimit:admin-*"):
            for key in _redis().scan_iter(pattern):
                _redis().delete(key)

    wipe()
    yield
    wipe()


def _admin(db, **fields) -> User:
    user = User(is_active=True, is_admin=True, **fields)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# --- open, refresh, remind, close -------------------------------------------------

def test_a_critical_problem_pushes_once_reminds_and_resolves(admin_db):
    pushed = []
    down = [Problem("site", "🚨 האתר לא עונה", CRITICAL)]

    assert incidents.sync(admin_db, "server", down, now=NOW, notify=pushed.append) == ["🚨 האתר לא עונה"]
    incidents.sync(admin_db, "server", down, now=NOW + timedelta(minutes=10), notify=pushed.append)
    assert len(pushed) == 1

    incidents.sync(admin_db, "server", down, now=NOW + timedelta(hours=incidents.REMIND_HOURS), notify=pushed.append)
    assert pushed[1].startswith("🔁 עדיין:")

    incidents.sync(admin_db, "server", [], now=NOW + timedelta(hours=13), notify=pushed.append)
    assert pushed[2].startswith("✅ נפתר אחרי 780 דקות")
    [row] = admin_db.exec(select(Incident)).all()
    assert row.resolved_at == NOW + timedelta(hours=13)

    # It comes back: a new occurrence, a new row.
    incidents.sync(admin_db, "server", down, now=NOW + timedelta(hours=14), notify=pushed.append)
    assert len(admin_db.exec(select(Incident)).all()) == 2


def test_a_warning_never_pushes(admin_db):
    pushed = []
    incidents.sync(admin_db, "server", [Problem("disk", "⚠️ 86%")], now=NOW, notify=pushed.append)
    incidents.sync(admin_db, "server", [], now=NOW + timedelta(hours=1), notify=pushed.append)
    assert pushed == []


def test_acknowledged_stops_the_reminders(admin_db):
    pushed = []
    down = [Problem("down", "🚨 worker", CRITICAL)]
    incidents.sync(admin_db, "server", down, now=NOW, notify=pushed.append)
    row = admin_db.exec(select(Incident)).one()
    assert incidents.acknowledge(admin_db, row.id, now=NOW + timedelta(minutes=5))
    assert not incidents.acknowledge(admin_db, row.id)  # once

    incidents.sync(admin_db, "server", down, now=NOW + timedelta(hours=13), notify=pushed.append)
    assert len(pushed) == 1


def test_sources_are_kept_apart(admin_db):
    incidents.sync(admin_db, "app", [Problem("queue:coach", "x")], now=NOW, notify=lambda _t: None)
    incidents.sync(admin_db, "server", [], now=NOW, notify=lambda _t: None)
    assert admin_db.exec(select(Incident)).one().resolved_at is None


def test_a_failed_push_keeps_the_incident(admin_db):
    def broken(_text):
        raise RuntimeError("push service down")

    assert incidents.sync(admin_db, "server", [Problem("site", "x", CRITICAL)], now=NOW, notify=broken) == []
    assert admin_db.exec(select(Incident)).one().resolved_at is None


def test_pushes_go_to_admins_only_and_open_the_issues_screen(admin_db, monkeypatch):
    boss = _admin(admin_db)
    member = User(is_active=True)
    admin_db.add(member)
    admin_db.commit()
    calls = []
    monkeypatch.setattr(push, "send_to_user", lambda _s, uid, text, link=None, tag=None: calls.append((uid, link)) or 1)

    assert incidents.push_admins(admin_db, "🚨 x") == 1
    assert calls == [(boss.id, {"type": "admin", "section": "issues"})]
    assert push.url_for({"type": "admin", "section": "issues"}) == "/?admin=issues"


def test_old_samples_and_closed_incidents_are_pruned(admin_db):
    old = NOW - timedelta(days=200)
    admin_db.add(ServerSample(at=old))
    admin_db.add(ServerSample(at=NOW))
    admin_db.add(Incident(source="app", key="a", severity=WARNING, text="x", opened_at=old, last_seen_at=old, resolved_at=old))
    admin_db.add(Incident(source="app", key="b", severity=WARNING, text="x", opened_at=old, last_seen_at=old))
    admin_db.commit()
    incidents.prune(admin_db, now=NOW)
    assert len(admin_db.exec(select(ServerSample)).all()) == 1
    assert [i.key for i in admin_db.exec(select(Incident))] == ["b"]  # still open: kept


# --- the host's report and fallback -----------------------------------------------

def test_the_server_report_is_stored_and_answers_with_push_addresses(admin_db, monkeypatch):
    from app.ops import server_report

    boss = _admin(admin_db)
    admin_db.add(PushSubscription(user_id=boss.id, endpoint="https://push.example/1", p256dh="k", auth="a"))
    admin_db.commit()
    monkeypatch.setattr(incidents, "push_admins", lambda *_a, **_k: 0)
    report = {
        "sample": {"load1": 0.5, "cpu_count": 2, "mem_used_pct": 61, "disk_used_pct": 40, "services_up": 9,
                   "services_total": 9, "site_ok": True, "error_lines": 0, "backup_age_h": 3, "commit": "abc1234",
                   "id": 999, "evil": 1},
        "problems": [{"key": "memory", "severity": "warning", "text": "⚠️ זיכרון"},
                     {"key": "down", "severity": "whatever", "text": "x"}],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(report)))
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)

    assert server_report.main() == 0
    assert json.loads(out.getvalue()) == {"subs": [{"endpoint": "https://push.example/1", "p256dh": "k", "auth": "a"}]}
    sample = admin_db.exec(select(ServerSample)).one()
    assert (sample.commit, sample.services_up) == ("abc1234", 9) and sample.id != 999
    rows = {i.key: i.severity for i in admin_db.exec(select(Incident))}
    assert rows == {"memory": WARNING, "down": WARNING}  # an unknown severity is never critical


def test_the_fallback_push_needs_no_database(monkeypatch):
    from app.ops import fallback_push

    sent = []
    monkeypatch.setattr(push, "enabled", lambda: True)
    monkeypatch.setattr(push, "_send_one", lambda sub, data: sent.append((sub.endpoint, data["url"])) or None)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"text": "🚨 down", "subs": [{"endpoint": "https://push.example/1", "p256dh": "k", "auth": "a"}]}
    )))
    monkeypatch.setattr("sys.stdout", io.StringIO())
    assert fallback_push.main() == 0
    assert sent == [("https://push.example/1", "/?admin=issues")]


# --- the screens ---------------------------------------------------------------------

def test_the_server_screen_before_the_first_reading(admin_db):
    report = admin_reports.build(admin_db, "server", 7, now=NOW.replace(tzinfo=timezone.utc))
    assert report["now"] is None and report["points"] == []
    assert admin_reports.build(admin_db, "issues", 7, now=NOW.replace(tzinfo=timezone.utc))["open"] == []


def test_server_and_issues_reports(admin_db):
    now = NOW.replace(tzinfo=timezone.utc)
    for minutes in (30, 20, 10):
        admin_db.add(ServerSample(at=NOW - timedelta(minutes=minutes), load1=1.0, cpu_count=2, mem_used_pct=50,
                                  disk_used_pct=40, services_up=8, services_total=9, commit="abc1234"))
    admin_db.add(Incident(source="server", key="site", severity=CRITICAL, text="🚨", opened_at=NOW - timedelta(hours=1),
                          last_seen_at=NOW))
    admin_db.add(Incident(source="app", key="queue:coach", severity=WARNING, text="⚠️",
                          opened_at=NOW - timedelta(hours=3), last_seen_at=NOW, resolved_at=NOW - timedelta(hours=2)))
    admin_db.commit()

    server = admin_reports.build(admin_db, "server", 7, now=now)
    assert server["now"]["commit"] == "abc1234" and server["now"]["stale"] is False
    assert [p["load_pct"] for p in server["points"]] == [50.0, 50.0, 50.0]
    assert server["points"][0]["services_down"] == 1

    issues = admin_reports.build(admin_db, "issues", 7, now=now)
    assert [i["key"] for i in issues["open"]] == ["site"] and issues["open"][0]["minutes"] == 60
    assert issues["resolved"][0]["label"] == "עומס בתור" and issues["counts"]["median_minutes"] == 60

    assert admin_reports.build(admin_db, "overview", 7, now=now)["issues"] == {"open": 1, "critical": 1}


def test_acknowledge_is_admins_only_and_runs_in_the_worker(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    assert _login(client).status_code == 200
    assert client.post("/api/admin/incidents/5/ack", headers=CSRF).status_code == 403

    user = admin_db.get(User, me)
    user.is_admin = True
    admin_db.add(user)
    admin_db.commit()
    assert client.post("/api/admin/incidents/5/ack").status_code == 403  # no same-site header
    assert "job" in client.post("/api/admin/incidents/5/ack", headers=CSRF).json()
    assert [c.kwargs["args"] for c in outbox.call_args_list if c.args[0] == "app.tasks.acknowledge_incident_task"] == [[me, 5]]


def test_the_acknowledge_task_clears_the_cached_screens(admin_db, monkeypatch):
    from app import tasks

    admin_db.add(Incident(source="server", key="site", severity=CRITICAL, text="x", opened_at=NOW, last_seen_at=NOW))
    admin_db.commit()
    row = admin_db.exec(select(Incident)).one()
    boss = User(is_active=True, is_admin=True)
    admin_db.add(boss)
    admin_db.commit()
    admin_reports.keep("issues", 7, {"open": []})
    admin_reports.keep("overview", 7, {"x": 1})

    assert tasks.acknowledge_incident_task(boss.id, row.id) == {"ok": True}
    assert admin_reports.cached("issues", 7) is None and admin_reports.cached("overview", 7) is None


def test_no_owner_message_goes_to_telegram(admin_db, monkeypatch):
    """The point of stage B: health problems and new members reach the dashboard and the phone only."""
    from app import tasks

    sent = []
    monkeypatch.setattr(tasks, "send_telegram_message", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(incidents, "push_admins", lambda *_a, **_k: 0)
    monkeypatch.setattr("app.services.health.backed_up_queues", lambda _r: [Problem("queue:coach", "x", CRITICAL)])
    tasks.health_check_task()
    tasks.admin_notice_task("🆕", "users")
    assert sent == []
    assert admin_db.exec(select(Incident)).one().key == "queue:coach"


def test_the_new_member_notice_names_them(admin_db):
    from app.services.admin_view import new_member_notice

    assert "דנה" in new_member_notice(admin_db, SimpleNamespace(id=4, display_name="דנה", telegram_username=None))
    assert "@ron" in new_member_notice(admin_db, SimpleNamespace(id=5, display_name=None, telegram_username="ron"))
