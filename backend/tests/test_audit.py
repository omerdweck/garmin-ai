"""The security log's service: pause/resume, deletion, pruning and the owner's view."""
from datetime import timedelta

from sqlmodel import select

from app.models.audit_event import RETENTION_DAYS, AuditEvent
from app.models.garmin_account import GarminAccount
from app.models.user import User
from app.models.web_auth import naive_now
from app.services import audit
from app.services.account_lifecycle import delete_user_completely, disconnect, reconnect
from app.services.admin_view import format_audit


def _user(session, chat_id=555):
    user = User(telegram_chat_id=chat_id, is_active=True)
    session.add(user)
    session.commit()
    session.add(GarminAccount(user_id=user.id, encrypted_token="x"))
    session.commit()
    return user.id


def _events(session):
    session.expire_all()
    return [(e.event, e.user_id) for e in session.exec(select(AuditEvent).order_by(AuditEvent.id))]


def test_pausing_and_resuming_garmin_is_logged(session):
    user_id = _user(session)
    disconnect(session, user_id)
    reconnect(session, user_id)
    assert _events(session) == [(audit.GARMIN_PAUSED, user_id), (audit.GARMIN_RESUMED, user_id)]


def test_deleting_an_account_erases_its_log_but_records_that_it_happened(session):
    user_id = _user(session)
    other = _user(session, chat_id=777)
    audit.record(session, audit.LOGIN_OK, user_id=user_id, ip="1.2.3.4")
    audit.record(session, audit.LOGIN_OK, user_id=other, ip="5.6.7.8")

    delete_user_completely(session, user_id)

    assert _events(session) == [(audit.LOGIN_OK, other), (audit.ACCOUNT_DELETED, None)]


def test_a_broken_log_never_breaks_the_action(session, monkeypatch):
    user_id = _user(session)
    def broken(*_):
        raise RuntimeError("db down")

    monkeypatch.setattr(audit, "naive_now", broken)
    disconnect(session, user_id)  # must not raise
    assert session.get(GarminAccount, session.exec(select(GarminAccount.id)).first()).disconnected_at is not None


def test_old_events_are_pruned(session):
    audit.record(session, audit.LOGIN_OK, user_id=1)
    session.exec(select(AuditEvent)).one().at = naive_now() - timedelta(days=RETENTION_DAYS + 1)
    session.commit()
    audit.record(session, audit.LOGIN_OK, user_id=2)
    assert audit.prune(session) == 1
    assert [e for _, e in _events(session)] == [2]


def test_the_owner_sees_labels_and_can_filter_by_user(session):
    audit.record(session, audit.LOGIN_OK, user_id=1, ip="1.2.3.4")
    audit.record(session, audit.PASSWORD_RESET, user_id=2)
    everyone = format_audit(session)
    assert "כניסה לאתר" in everyone and "איפוס סיסמה" in everyone and "`1.2.3.4`" in everyone
    only_two = format_audit(session, 2)
    assert "איפוס סיסמה" in only_two and "כניסה לאתר" not in only_two
