"""
Work that waits on Claude runs on its own queue and worker, and scheduled
AI work stops when that user's monthly limit is reached.
"""

from unittest.mock import patch

import pytest

import app.tasks  # noqa: F401  - registers the tasks
from app.celery_app import CHAT_QUEUE, COACH_QUEUE, celery_app
from app.models.usage_event import UsageEvent
from app.tasks import send_daily_summary_task, send_weekly_summary_task

AI_TASKS = {
    "app.tasks.send_daily_summary_task",
    "app.tasks.send_weekly_summary_task", "app.tasks.saturday_review_task",
    "app.tasks.deliver_coach_event_task",
}


def _queue(task_name):
    route = celery_app.amqp.router.route({}, task_name)
    return route["queue"].name


@pytest.mark.parametrize("task_name", sorted(AI_TASKS))
def test_ai_tasks_go_to_the_coach_queue(task_name):
    assert _queue(task_name) == COACH_QUEUE


def test_a_question_from_the_website_does_not_wait_behind_summaries():
    assert _queue("app.tasks.web_coach_turn_task") == CHAT_QUEUE


def test_everything_else_stays_on_the_default_queue():
    # A sync must never wait behind a summary.
    others = [n for n in celery_app.tasks if n.startswith("app.tasks.") and n not in AI_TASKS | {"app.tasks.web_coach_turn_task"}]
    assert others, "expected sync and dispatch tasks"
    assert {_queue(n) for n in others} == {"celery"}


@pytest.fixture
def over_limit(session, make_user):
    me = make_user()
    session.add(UsageEvent(user_id=me.id, kind="chat", model="m", cost_usd=10_000.0))
    session.commit()
    return me


def test_daily_summary_stops_at_the_users_limit(over_limit):
    with patch("app.tasks.generate_daily_summary") as generate:
        send_daily_summary_task(over_limit.id)
    generate.assert_not_called()


def test_weekly_summary_stops_at_the_users_limit(over_limit):
    with patch("app.tasks.generate_weekly_summary") as generate:
        send_weekly_summary_task(over_limit.id)
    generate.assert_not_called()


def test_one_users_spending_does_not_stop_another(over_limit, make_user):
    with patch("app.tasks.generate_daily_summary", return_value=None) as generate:
        send_daily_summary_task(make_user().id)
    generate.assert_called_once()


@pytest.mark.parametrize("limit, runs", [(None, False), (20.0, True), (0, False)])
def test_the_summary_follows_the_personal_limit(session, make_user, limit, runs):
    me = make_user(monthly_cost_limit_usd=limit)
    session.add(UsageEvent(user_id=me.id, kind="chat", model="m", cost_usd=10.0))
    session.commit()
    with patch("app.tasks.generate_daily_summary", return_value=None) as generate:
        send_daily_summary_task(me.id)
    assert generate.called is runs


@pytest.mark.parametrize("limit", [None, 0])
def test_summary_runs_while_under_the_limit(session, make_user, limit):
    # 0 blocks the chat only.
    me = make_user(monthly_cost_limit_usd=limit)
    with patch("app.tasks.generate_daily_summary", return_value=None) as generate:
        send_daily_summary_task(me.id)
    generate.assert_called_once()
