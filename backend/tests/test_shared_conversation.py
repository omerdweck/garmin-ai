"""
One user, one conversation, whichever channel they write from.

The website and the bot are two doors into the same coach. What the coach
knows about someone - the recent conversation, the profile, the notes -
belongs to the user, not to the channel, so a question asked on the website
is answered by a coach that remembers what was said in Telegram, and the
other way round. The channel label only records where each message came from.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.core import claude_client
from app.core.config import settings
from app.models.chat_message import CHANNEL_SYSTEM, CHANNEL_TELEGRAM, CHANNEL_WEB, ChatMessage
from app.services.athlete_profile import add_note


@pytest.fixture
def captured(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    calls = []

    def fake_call(client, **kwargs):
        # A copy: chat_with_coach keeps appending to the same list afterwards.
        calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="תשובה")])

    with patch.object(claude_client, "_call_claude", side_effect=fake_call):
        yield calls


def _texts(messages):
    return [m["content"] for m in messages if isinstance(m["content"], str)]


def test_a_web_question_sees_the_telegram_conversation(session, make_user, captured):
    me = make_user()
    claude_client.chat_with_coach(session, me, "יש לי מרתון באפריל", channel=CHANNEL_TELEGRAM)

    claude_client.chat_with_coach(session, me, "מה התוכנית?", channel=CHANNEL_WEB)

    replayed = _texts(captured[1]["messages"])
    assert "יש לי מרתון באפריל" in replayed


def test_and_a_telegram_question_sees_the_web_conversation(session, make_user, captured):
    me = make_user()
    claude_client.chat_with_coach(session, me, "הברך כואבת לי", channel=CHANNEL_WEB)

    claude_client.chat_with_coach(session, me, "אפשר לרוץ היום?", channel=CHANNEL_TELEGRAM)

    assert "הברך כואבת לי" in _texts(captured[1]["messages"])


def test_each_message_is_labelled_with_its_channel(session, make_user, captured):
    me = make_user()
    claude_client.chat_with_coach(session, me, "שאלה מהאתר", channel=CHANNEL_WEB)

    rows = session.exec(select(ChatMessage).where(ChatMessage.user_id == me.id).order_by(ChatMessage.id)).all()
    # The question and its answer both belong to the channel it was asked in.
    assert [(r.role, r.channel) for r in rows] == [("user", CHANNEL_WEB), ("assistant", CHANNEL_WEB)]


def test_the_bot_keeps_writing_telegram_rows_without_any_change(session, make_user, captured):
    # The bot calls chat_with_coach exactly as before (no channel argument).
    me = make_user()
    claude_client.chat_with_coach(session, me, "היי")

    channels = session.exec(select(ChatMessage.channel).where(ChatMessage.user_id == me.id)).all()
    assert set(channels) == {CHANNEL_TELEGRAM}


def test_the_coachs_own_messages_are_in_the_history_of_every_channel(session, make_user, captured):
    me = make_user()
    session.add(ChatMessage(user_id=me.id, role="user", content="רצתי היום", channel=CHANNEL_TELEGRAM))
    session.add(ChatMessage(user_id=me.id, role="assistant", content="ריצה יפה, דופק נמוך", channel=CHANNEL_SYSTEM))
    session.commit()

    claude_client.chat_with_coach(session, me, "למה אמרת שהדופק נמוך?", channel=CHANNEL_WEB)

    assert "ריצה יפה, דופק נמוך" in _texts(captured[0]["messages"])


def test_long_term_notes_reach_the_coach_in_every_channel(session, make_user, captured):
    me = make_user()
    add_note(session, me.id, "אלרגי לבוטנים")

    claude_client.chat_with_coach(session, me, "מה לאכול לפני ריצה?", channel=CHANNEL_WEB)

    system_text = " ".join(block["text"] for block in captured[0]["system"])
    assert "אלרגי לבוטנים" in system_text


def test_conversations_never_cross_between_users(session, make_user, captured):
    me, other = make_user(), make_user()
    claude_client.chat_with_coach(session, other, "סוד של משתמש אחר", channel=CHANNEL_TELEGRAM)

    claude_client.chat_with_coach(session, me, "היי", channel=CHANNEL_WEB)

    assert "סוד של משתמש אחר" not in _texts(captured[1]["messages"])


def test_a_question_is_stamped_when_asked_not_when_answered(session, make_user, monkeypatch):
    """What the coach builds during a turn falls between the question and its reply (the website's order)."""
    from datetime import datetime, timezone

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    during = []

    def fake_call(client, **kwargs):
        during.append(datetime.now(timezone.utc).replace(tzinfo=None))
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="תשובה")])

    me = make_user()
    with patch.object(claude_client, "_call_claude", side_effect=fake_call):
        claude_client.chat_with_coach(session, me, "תבנה לי אימון", channel=CHANNEL_WEB)
    question, reply = session.exec(select(ChatMessage).where(ChatMessage.user_id == me.id).order_by(ChatMessage.id)).all()
    assert (question.role, reply.role) == ("user", "assistant")
    assert question.created_at.replace(tzinfo=None) <= during[0] <= reply.created_at.replace(tzinfo=None)
