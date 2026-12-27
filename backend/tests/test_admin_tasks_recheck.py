# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
The worker asks the database who is an admin, each time. Taking the flag
away, or switching the account off, stops even what was already queued.
"""

import inspect
from unittest.mock import patch

import pytest
from sqlmodel import select

from app import tasks
from app.models.audit_event import AuditEvent
from app.models.feedback import Feedback
from app.models.incident import CRITICAL, Incident
from app.models.join_request import STATUS_PENDING, JoinRequest
from app.models.user import User
from app.models.web_auth import SIGNUP_PENDING, WebSignup, naive_now
from app.services import admin_actions, audit
from tests.test_web_auth_api import admin_db, migrated  # noqa: F401


@pytest.fixture
def world(admin_db):
    """One of everything an admin can act on. Returns the member's id."""
    member = User(is_active=True, display_name="דנה")
    admin_db.add(member)
    admin_db.commit()
    admin_db.add(JoinRequest(telegram_chat_id=777, status=STATUS_PENDING))
    admin_db.add(WebSignup(
        id=1, email="ron@example.com", password_hash="x", display_name="רון", status=SIGNUP_PENDING,
        terms_accepted_at=naive_now(),
    ))
    admin_db.add(Feedback(id=1, user_id=member.id, channel="web", category="bug", text="x"))
    admin_db.add(Incident(id=1, source="server", key="site", severity=CRITICAL, text="x"))
    admin_db.commit()
    return member.id


# Every worker task that acts for an admin, with arguments that would succeed.
ADMIN_TASKS = {
    "admin_set_limit_task": lambda admin, member: (admin, member, 0),
    "admin_delete_user_task": lambda admin, member: (admin, member, "דנה"),
    "admin_join_decision_task": lambda admin, member: (admin, 777, True),
    "admin_signup_decision_task": lambda admin, member: (admin, 1, True),
    "admin_report_task": lambda admin, member: (admin, f"member-{member}", 7),
    "acknowledge_incident_task": lambda admin, member: (admin, 1),
    "feedback_status_task": lambda admin, member: (admin, 1, "done"),
    "feedback_reply_task": lambda admin, member: (admin, 1, "תודה"),
}


def test_every_admin_task_is_listed_here():
    named = {name for name, fn in vars(tasks).items() if hasattr(fn, "delay") and "admin_id" in inspect.signature(fn.run).parameters}
    assert named == set(ADMIN_TASKS)


def test_every_worker_task_the_admin_routes_start_carries_the_admin():
    from app.routers import admin

    source = inspect.getsource(admin)
    started = {name for name in vars(tasks) if f'"app.tasks.{name}"' in source}
    assert started == set(ADMIN_TASKS)


@pytest.mark.parametrize("task", ADMIN_TASKS)
@pytest.mark.parametrize("who", ["a member", "a switched off admin", "nobody"])
def test_a_task_for_someone_who_is_not_an_admin_does_nothing(admin_db, world, task, who):
    if who == "nobody":
        actor = 999
    else:
        row = User(is_active=who == "a member", is_admin=who != "a member")
        admin_db.add(row)
        admin_db.commit()
        actor = row.id

    with patch("app.tasks.send_telegram_message") as told, patch.object(tasks.send_email_task, "delay") as mailed:
        result = getattr(tasks, task)(*ADMIN_TASKS[task](actor, world))

    assert result == {"ok": False, "message": "הפעולה הזו פתוחה רק למנהל."}
    told.assert_not_called()
    mailed.assert_not_called()
    admin_db.expire_all()
    assert admin_db.get(User, world).monthly_cost_limit_usd is None
    assert admin_db.exec(select(JoinRequest)).one().status == STATUS_PENDING
    assert admin_db.get(WebSignup, 1).status == SIGNUP_PENDING
    assert admin_db.get(Incident, 1).acknowledged_at is None
    assert (admin_db.get(Feedback, 1).status, admin_db.get(Feedback, 1).admin_reply) == ("new", None)
    [event] = admin_db.exec(select(AuditEvent)).all()
    assert event.event == audit.ADMIN_DENIED and event.user_id == (None if who == "nobody" else actor)


@pytest.mark.parametrize("task", ADMIN_TASKS)
def test_the_same_task_works_for_an_admin(admin_db, world, task):
    boss = User(is_active=True, is_admin=True)
    admin_db.add(boss)
    admin_db.commit()
    with patch("app.tasks.send_telegram_message"), patch.object(tasks.send_email_task, "delay"):
        assert getattr(tasks, task)(*ADMIN_TASKS[task](boss.id, world))["ok"] is True


def test_the_service_checks_too(admin_db, world):
    with pytest.raises(admin_actions.ActionError):
        admin_actions.set_limit(admin_db, world, world, 1000)
