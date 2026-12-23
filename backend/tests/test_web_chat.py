"""
The coach chat on the website: one conversation with Telegram, proposal
cards that can be answered from either channel, and a worker that turns
every failure into a line in the chat.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

import app.tasks as tasks
from app.core import clock
from app.core.claude_client import ClaudeUnavailableError, _execute_tool
from app.core.config import settings
from app.core.garmin_client import GarminRateLimitError
from app.models.chat_message import CHANNEL_SYSTEM, CHANNEL_TELEGRAM, CHANNEL_WEB, ChatMessage
from app.models.training_plan import TrainingPlan
from app.models.workout import STATUS_DRAFT, STATUS_PLANNED, STATUS_REMOVED, STATUS_SENT, StoredWorkout
from app.services import coach_turn, web_chat
from app.services import workouts as workout_service
from app.services.usage_limits import QuotaExceeded
from tests.workout_examples import EXAMPLES


@pytest.fixture
def today():
    return clock.today()


@pytest.fixture
def sends_everything(monkeypatch):
    """Every sport may go to the watch, as for the owner."""
    monkeypatch.setattr(workout_service, "can_send_to_watch", lambda user, sport: True)


def tool(session, user, name, payload):
    return json.loads(_execute_tool(session, user, name, payload))


def say(session, user, role, content, channel, minutes_ago=0):
    session.add(
        ChatMessage(
            user_id=user.id, role=role, content=content, channel=channel,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        )
    )
    session.commit()


def fake_send(session, user, workout_id, day):
    row = session.get(StoredWorkout, workout_id)
    row.status = STATUS_SENT
    row.scheduled_for = day
    session.add(row)
    session.commit()
    return row


# --- the conversation --------------------------------------------------------------


def test_the_history_is_one_conversation_across_channels(session, make_user):
    me, other = make_user(), make_user()
    say(session, me, "user", "שאלה מטלגרם", CHANNEL_TELEGRAM, minutes_ago=3)
    say(session, me, "assistant", "תשובה בטלגרם", CHANNEL_TELEGRAM, minutes_ago=2)
    say(session, me, "assistant", "סיכום אחרי אימון", CHANNEL_SYSTEM, minutes_ago=1)
    say(session, me, "user", "המשך באתר", CHANNEL_WEB)
    say(session, other, "user", "של מישהו אחר", CHANNEL_WEB)

    page = web_chat.history(session, me.id)
    assert [m["content"] for m in page["messages"]] == ["שאלה מטלגרם", "תשובה בטלגרם", "סיכום אחרי אימון", "המשך באתר"]
    assert [m["channel"] for m in page["messages"]] == ["telegram", "telegram", "system", "web"]
    assert page["more"] is False


def test_older_messages_come_a_page_at_a_time(session, make_user):
    me = make_user()
    for i in range(5):
        say(session, me, "user", f"m{i}", CHANNEL_WEB, minutes_ago=10 - i)
    first = web_chat.history(session, me.id, limit=2)
    assert [m["content"] for m in first["messages"]] == ["m3", "m4"] and first["more"]
    older = web_chat.history(session, me.id, before_id=first["messages"][0]["id"], limit=2)
    assert [m["content"] for m in older["messages"]] == ["m1", "m2"] and older["more"]


# --- the cards ---------------------------------------------------------------------


def test_every_waiting_proposal_is_a_card(session, make_user, today):
    me = make_user()
    session.add(TrainingPlan(user_id=me.id, discipline="running", plan="p", is_active=False))
    session.commit()
    single = tool(session, me, "build_workout", EXAMPLES["running"])
    week = tool(
        session, me, "build_week",
        {"workouts": [{**EXAMPLES["strength"], "date": (today + timedelta(days=d)).isoformat()} for d in (1, 3)]},
    )

    cards = web_chat.pending_cards(session, me.id)
    assert [c["kind"] for c in cards] == ["plan", "workout", "week"]
    assert cards[1]["id"] == single["workout_id"] and cards[1]["days"][0]["date"] == today.isoformat()
    assert cards[2]["proposal_id"] == week["proposal_id"] and len(cards[2]["workouts"]) == 2
    # Each card says when it was proposed, in a message's shape (UTC, no zone),
    # so the page can place it in the conversation instead of after it.
    times = [datetime.fromisoformat(c["created_at"]) for c in cards]
    assert all(t.tzinfo is None for t in times) and times[1] <= times[2]


def test_another_members_proposals_never_show(session, make_user):
    me, other = make_user(), make_user()
    tool(session, other, "build_workout", EXAMPLES["running"])
    session.add(TrainingPlan(user_id=other.id, discipline="running", plan="p", is_active=False))
    session.commit()
    assert web_chat.pending_cards(session, me.id) == []


def test_a_plan_approved_in_telegram_is_gone_from_the_website(session, make_user):
    me = make_user()
    session.add(TrainingPlan(user_id=me.id, discipline="running", plan="p", is_active=False))
    session.commit()
    assert web_chat.act_on_card(session, me.id, "plan_approve").startswith("✅")
    assert web_chat.pending_cards(session, me.id) == []
    with pytest.raises(web_chat.CardError, match="כבר"):
        web_chat.act_on_card(session, me.id, "plan_approve")


def test_saving_a_workout_for_a_day(session, make_user, today):
    me = make_user()
    built = tool(session, me, "build_workout", EXAMPLES["running"])
    day = today + timedelta(days=2)
    web_chat.act_on_card(session, me.id, "workout_save", built["workout_id"], day.isoformat())
    row = session.get(StoredWorkout, built["workout_id"])
    assert row.status == STATUS_PLANNED and row.scheduled_for == day
    # Decided: a second click (or Telegram's button) is told so.
    with pytest.raises(web_chat.CardError, match="כבר החלטת"):
        web_chat.act_on_card(session, me.id, "workout_save", built["workout_id"], day.isoformat())


def test_sending_a_workout_to_the_watch(session, make_user, today, sends_everything):
    me = make_user()
    built = tool(session, me, "build_workout", EXAMPLES["running"])
    with patch.object(workout_service, "send_to_watch", side_effect=fake_send):
        message = web_chat.act_on_card(session, me.id, "workout_send", built["workout_id"], today.isoformat())
    assert "Garmin" in message
    assert session.get(StoredWorkout, built["workout_id"]).status == STATUS_SENT


def test_garmin_saying_slow_down_still_keeps_the_day(session, make_user, today, sends_everything):
    me = make_user()
    built = tool(session, me, "build_workout", EXAMPLES["running"])
    with patch.object(workout_service, "send_to_watch", side_effect=GarminRateLimitError("slow")):
        with pytest.raises(web_chat.CardError, match="נשמר"):
            web_chat.act_on_card(session, me.id, "workout_send", built["workout_id"], today.isoformat())
    assert session.get(StoredWorkout, built["workout_id"]).status == STATUS_PLANNED


def test_a_sport_not_open_for_the_watch_is_refused(session, make_user, today, monkeypatch):
    me = make_user()
    monkeypatch.setattr(settings, "workout_upload_sports", "")
    monkeypatch.setattr(settings, "admin_chat_id", None)
    built = tool(session, me, "build_workout", EXAMPLES["running"])
    with pytest.raises(web_chat.CardError, match="עוד לא פתוחה"):
        web_chat.act_on_card(session, me.id, "workout_send", built["workout_id"], today.isoformat())


def test_a_day_too_far_or_in_the_past_is_refused(session, make_user, today):
    me = make_user()
    built = tool(session, me, "build_workout", EXAMPLES["running"])
    for day in (today - timedelta(days=1), today + timedelta(days=60)):
        with pytest.raises(web_chat.CardError):
            web_chat.act_on_card(session, me.id, "workout_save", built["workout_id"], day.isoformat())


def test_someone_elses_workout_cannot_be_touched(session, make_user, today):
    me, other = make_user(), make_user()
    theirs = tool(session, other, "build_workout", EXAMPLES["running"])
    with pytest.raises(web_chat.CardError, match="לא קיים"):
        web_chat.act_on_card(session, me.id, "workout_discard", theirs["workout_id"])
    assert session.get(StoredWorkout, theirs["workout_id"]).status == STATUS_DRAFT


def test_the_whole_week_to_the_watch(session, make_user, today, sends_everything, monkeypatch):
    monkeypatch.setattr(web_chat, "SEND_SPACING_SECONDS", 0)
    me = make_user()
    week = tool(
        session, me, "build_week",
        {"workouts": [{**EXAMPLES["running"], "date": (today + timedelta(days=d)).isoformat()} for d in (1, 2, 4)]},
    )
    calls = []

    def flaky(session_, user, workout_id, day):
        calls.append(workout_id)
        if len(calls) == 2:
            raise GarminRateLimitError("slow")
        return fake_send(session_, user, workout_id, day)

    with patch.object(workout_service, "send_to_watch", side_effect=flaky):
        message = web_chat.act_on_card(session, me.id, "week_all", proposal_id=week["proposal_id"])

    rows = workout_service.proposal_rows(session, me.id, week["proposal_id"])
    # Garmin's "slow down" stops the sending, never the saving.
    assert [r.status for r in rows] == [STATUS_SENT, STATUS_PLANNED, STATUS_PLANNED]
    assert len(calls) == 2 and "3 אימונים נשמרו" in message and "הגבילו" in message


def test_dropping_a_week(session, make_user, today):
    me = make_user()
    week = tool(
        session, me, "build_week",
        {"workouts": [{**EXAMPLES["running"], "date": (today + timedelta(days=1)).isoformat()}]},
    )
    web_chat.act_on_card(session, me.id, "week_drop", proposal_id=week["proposal_id"])
    assert web_chat.pending_cards(session, me.id) == []
    with pytest.raises(web_chat.CardError, match="כבר טופלה"):
        web_chat.act_on_card(session, me.id, "week_keep", proposal_id=week["proposal_id"])


# --- the worker -----------------------------------------------------------------------


def test_a_turn_from_the_website_is_labelled_web(make_user):
    me = make_user()
    with patch.object(coach_turn, "run_coach_turn", return_value=("שלום", {"build_workout"})) as turn:
        assert tasks.web_coach_turn_task(me.id, "היי") == {"ok": True, "reply": "שלום", "tools": ["build_workout"]}
    assert turn.call_args.kwargs["channel"] == CHANNEL_WEB


@pytest.mark.parametrize(
    "failure, words",
    [
        (QuotaExceeded("הגעת למכסה"), "הגעת למכסה"),
        (coach_turn.CoachBusy(), "אני עוד עונה"),
        (ClaudeUnavailableError("down"), "לא זמין"),
        (RuntimeError("boom"), "השתבש"),
    ],
)
def test_every_failure_is_a_line_in_the_chat(make_user, failure, words):
    me = make_user()
    with patch.object(coach_turn, "run_coach_turn", side_effect=failure):
        result = tasks.web_coach_turn_task(me.id, "היי")
    assert result["ok"] is False and words in result["message"]


def test_a_card_from_the_worker(session, make_user):
    me = make_user()
    session.add(TrainingPlan(user_id=me.id, discipline="running", plan="p", is_active=False))
    session.commit()
    assert tasks.web_card_action_task(me.id, "plan_discard", None, None, None)["ok"] is True
    assert tasks.web_card_action_task(me.id, "plan_discard", None, None, None)["ok"] is False


def test_a_website_members_old_version_still_comes_off_the_watch(session, make_user):
    me = make_user(telegram_chat_id=None)
    with patch.object(workout_service, "remove_from_watch") as removed, \
            patch.object(tasks, "send_telegram_message") as told:
        tasks.remove_workout_task(me.id, 42, True)
    removed.assert_called_once()
    told.assert_not_called()


def test_the_chat_screen_can_never_leave_a_draft_removed_by_accident(session, make_user, today):
    """discard only ever touches a draft that is still undecided."""
    me = make_user()
    built = tool(session, me, "build_workout", EXAMPLES["running"])
    web_chat.act_on_card(session, me.id, "workout_save", built["workout_id"], today.isoformat())
    with pytest.raises(web_chat.CardError):
        web_chat.act_on_card(session, me.id, "workout_discard", built["workout_id"])
    assert session.exec(select(StoredWorkout).where(StoredWorkout.status == STATUS_REMOVED)).all() == []


# --- one conversation in both places ----------------------------------------------


@pytest.fixture(autouse=True)
def bot_out():
    """What the worker would post to Telegram, captured (never sent from tests)."""
    with patch("app.services.chat_mirror.send_telegram_message") as sent:
        yield sent


def _posted(bot_out):
    return [(c.args[0], c.args[1], c.kwargs.get("reply_markup")) for c in bot_out.call_args_list]


def test_a_website_turn_shows_up_in_the_bot(make_user, bot_out):
    me = make_user()
    with patch.object(coach_turn, "run_coach_turn", return_value=("כדאי לנוח היום", set())):
        tasks.web_coach_turn_task(me.id, "לרוץ היום?")
    [(chat, question, _), (chat2, answer, _)] = _posted(bot_out)
    assert chat == chat2 == me.telegram_chat_id
    assert "שאלת באתר" in question and "לרוץ היום?" in question
    assert answer == "כדאי לנוח היום"
    assert bot_out.call_args_list[0].kwargs["markdown"] is False  # the member's words, not our Markdown


def test_a_proposal_from_the_website_gets_its_buttons_in_the_bot(make_user, bot_out):
    me = make_user()
    with patch.object(coach_turn, "run_coach_turn", return_value=("הנה תוכנית", {"set_training_plan"})):
        tasks.web_coach_turn_task(me.id, "תוכנית?")
    _, text, keyboard = _posted(bot_out)[-1]
    assert "לא* נכנסה למעקב" in text
    assert [b.callback_data for b in keyboard.inline_keyboard[0]] == ["plan:approve", "plan:discard"]


def test_a_website_only_member_has_nothing_to_mirror(make_user, bot_out):
    me = make_user(telegram_chat_id=None, email="web@example.com")
    with patch.object(coach_turn, "run_coach_turn", return_value=("שלום", set())):
        assert tasks.web_coach_turn_task(me.id, "היי")["ok"] is True
    bot_out.assert_not_called()


def test_telegram_trouble_never_fails_the_website(make_user, bot_out):
    me = make_user()
    bot_out.side_effect = RuntimeError("telegram down")
    with patch.object(coach_turn, "run_coach_turn", return_value=("שלום", set())):
        assert tasks.web_coach_turn_task(me.id, "היי") == {"ok": True, "reply": "שלום", "tools": []}


def test_a_failed_turn_echoes_only_the_question(make_user, bot_out):
    me = make_user()
    with patch.object(coach_turn, "run_coach_turn", side_effect=coach_turn.CoachBusy()):
        tasks.web_coach_turn_task(me.id, "היי")
    assert len(_posted(bot_out)) == 1


def test_a_card_answered_on_the_website_is_told_in_the_bot(session, make_user, bot_out):
    me = make_user()
    session.add(TrainingPlan(user_id=me.id, discipline="running", plan="p", is_active=False))
    session.commit()
    tasks.web_card_action_task(me.id, "plan_approve", None, None, None)
    [(chat, text, _)] = _posted(bot_out)
    assert chat == me.telegram_chat_id and "באתר" in text and "נכנסה למעקב" in text


def test_newer_lines_only_and_in_order(session, make_user):
    me = make_user()
    ids = []
    for i, channel in enumerate([CHANNEL_WEB, CHANNEL_TELEGRAM, CHANNEL_TELEGRAM]):
        row = ChatMessage(user_id=me.id, role="user", content=f"m{i}", channel=channel)
        session.add(row)
        session.commit()
        ids.append(row.id)
    page = web_chat.history(session, me.id, after_id=ids[0])
    assert [m["content"] for m in page["messages"]] == ["m1", "m2"] and page["more"] is False
    assert web_chat.history(session, me.id, after_id=ids[-1])["messages"] == []
    assert web_chat.history(session, me.id, after_id=0, limit=2)["more"] is True
