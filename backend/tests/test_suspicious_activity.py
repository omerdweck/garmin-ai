# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
What reaches the security log, what of it reaches the owner's phone, and what
is swept away once it is long dead.
"""

from datetime import timedelta

import pytest
from sqlmodel import select

from app import tasks
from app.models.audit_event import AuditEvent
from app.models.garmin_handoff import GarminTokenHandoff
from app.models.incident import Incident
from app.models.user import User
from app.models.web_auth import (
    PURPOSE_RESET_PASSWORD,
    PURPOSE_VERIFY_EMAIL,
    SIGNUP_APPROVED,
    SIGNUP_LINKING,
    SIGNUP_PENDING,
    SIGNUP_REJECTED,
    SIGNUP_UNVERIFIED,
    AuthToken,
    WebSession,
    WebSignup,
    naive_now,
)
from app.routers.admin import DENIED_LOGGED_PER_HOUR
from app.services import audit, incidents, web_auth
from tests.test_web_auth_api import _login, _member, admin_db, client, migrated, outbox  # noqa: F401


def _failed(db, times, ip="203.0.113.7", user_id=None, ago=timedelta(0)):
    for _ in range(times):
        db.add(AuditEvent(event=audit.LOGIN_FAILED, ip=ip, user_id=user_id, at=naive_now() - ago))
    db.commit()


# --- the log ---------------------------------------------------------------------

def test_a_refused_visit_to_the_admin_routes_is_logged_but_cannot_flood(client, admin_db, outbox):
    me = _member(client, admin_db, outbox)
    _login(client)
    for _ in range(DENIED_LOGGED_PER_HOUR + 5):
        assert client.get("/api/admin/report?section=users").status_code == 403
    rows = admin_db.exec(select(AuditEvent).where(AuditEvent.event == audit.ADMIN_DENIED)).all()
    assert len(rows) == DENIED_LOGGED_PER_HOUR
    assert rows[0].user_id == me and rows[0].ip and rows[0].detail == {"path": "/api/admin/report"}


def test_every_event_has_a_label():
    names = {v for k, v in vars(audit).items() if k.isupper() and isinstance(v, str)}
    assert names == set(audit.LABELS)


# --- the owner's phone --------------------------------------------------------------

def test_a_few_typos_are_not_an_attack(admin_db):
    _failed(admin_db, incidents.FAILED_LOGINS - 1)
    _failed(admin_db, 50, ago=incidents.SUSPICIOUS_WINDOW + timedelta(minutes=1))
    assert incidents.suspicious_activity(admin_db) == []


def test_a_burst_of_failed_logins_is_told_once(admin_db, monkeypatch):
    admin_db.add(User(id=4, is_active=True))
    admin_db.commit()
    _failed(admin_db, 20, user_id=4)
    _failed(admin_db, 15, ip="198.51.100.4")
    pushed = []
    monkeypatch.setattr(incidents, "push_admins", lambda _s, text, **_k: pushed.append(text))

    tasks.health_check_task()
    tasks.health_check_task()

    row = admin_db.exec(select(Incident).where(Incident.source == "security")).one()
    assert row.key == "failed_logins" and row.severity == "critical"
    [text] = pushed
    assert "35" in text and "#4 (20)" in text and "2 כתובות" in text


def test_repeated_attempts_on_the_admin_routes_are_told(admin_db):
    for user_id, times in ((4, incidents.DENIED_ADMIN), (5, incidents.DENIED_ADMIN - 1)):
        for _ in range(times):
            audit.record(admin_db, audit.ADMIN_DENIED, user_id=user_id)
    [problem] = incidents.suspicious_activity(admin_db)
    assert problem.key == "admin_denied:4" and "#4" in problem.text


def test_an_attack_that_ended_closes_its_incident(admin_db):
    _failed(admin_db, incidents.FAILED_LOGINS)
    pushed = []
    incidents.sync(admin_db, "security", incidents.suspicious_activity(admin_db), notify=pushed.append)
    later = naive_now() + incidents.SUSPICIOUS_WINDOW + timedelta(minutes=1)
    incidents.sync(admin_db, "security", incidents.suspicious_activity(admin_db, now=later), now=later, notify=pushed.append)
    assert admin_db.exec(select(Incident)).one().resolved_at is not None and len(pushed) == 2


# --- the nightly sweep ----------------------------------------------------------------

LONG_AGO = web_auth.KEEP_DEAD + timedelta(days=1)
RECENTLY = web_auth.KEEP_DEAD - timedelta(days=1)


@pytest.fixture
def member(admin_db):
    admin_db.add(User(id=1, is_active=True))
    admin_db.commit()
    return 1


def _token(name, expired_ago, **owner):
    return AuthToken(purpose=PURPOSE_RESET_PASSWORD, token_hash=name, expires_at=naive_now() - expired_ago, **owner)


def test_dead_links_go_and_live_ones_stay(admin_db, member):
    admin_db.add(_token("old", LONG_AGO, user_id=1))
    admin_db.add(_token("recent", RECENTLY, user_id=1))
    admin_db.add(_token("live", -timedelta(minutes=30), user_id=1))
    admin_db.commit()
    tasks.prune_audit_log()  # as beat runs it
    assert set(admin_db.exec(select(AuthToken.token_hash))) == {"recent", "live"}


def test_dead_sessions_go_and_live_ones_stay(admin_db, member):
    now = naive_now()
    for name, expires, revoked in (
        ("expired long ago", now - LONG_AGO, None),
        ("ended long ago", now + timedelta(days=1), now - LONG_AGO),
        ("ended recently", now + timedelta(days=1), now - RECENTLY),
        ("live", now + timedelta(days=1), None),
    ):
        admin_db.add(WebSession(user_id=1, refresh_hash=name, expires_at=expires, revoked_at=revoked))
    admin_db.commit()
    web_auth.prune(admin_db)
    assert set(admin_db.exec(select(WebSession.refresh_hash))) == {"ended recently", "live"}


def test_abandoned_signups_go_and_decided_ones_stay(admin_db, member):
    for i, status in enumerate(
        (SIGNUP_UNVERIFIED, SIGNUP_LINKING, SIGNUP_PENDING, SIGNUP_APPROVED, SIGNUP_REJECTED, SIGNUP_UNVERIFIED), start=1
    ):
        admin_db.add(WebSignup(
            id=i, email=f"{i}@example.com", password_hash="x", display_name="x", status=status,
            user_id=1 if status == SIGNUP_LINKING else None,
            terms_accepted_at=naive_now(), requested_at=naive_now() - LONG_AGO,
        ))
    admin_db.commit()
    # Asked long ago, and asked again today: its new link still has to work.
    admin_db.add(AuthToken(
        purpose=PURPOSE_VERIFY_EMAIL, token_hash="new", signup_id=6, expires_at=naive_now() + timedelta(hours=24)
    ))
    # The old link goes in the same sweep, before the signup it points at.
    admin_db.add(AuthToken(purpose=PURPOSE_VERIFY_EMAIL, token_hash="old", signup_id=1, expires_at=naive_now() - LONG_AGO))
    admin_db.commit()
    web_auth.prune(admin_db)
    assert set(admin_db.exec(select(WebSignup.id))) == {3, 4, 5, 6}


def test_a_garmin_token_nobody_took_goes(admin_db, member):
    admin_db.add(GarminTokenHandoff(user_id=1, sealed_token="x", created_at=naive_now() - LONG_AGO))
    admin_db.add(GarminTokenHandoff(user_id=1, sealed_token="y"))
    admin_db.commit()
    web_auth.prune(admin_db)
    assert admin_db.exec(select(GarminTokenHandoff.sealed_token)).all() == ["y"]
