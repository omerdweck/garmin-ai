"""The answer shown while it is written, and what a turn holds while it waits."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx2 as httpx  # what the SDK runs on
import pytest
from sqlmodel import Session

from app.core import claude_client
from app.db.session import engine
from app.models.user import User
from app.services import live_answer
from app.services.sync_lock import _redis
from tests.test_week_plan import FakeClient, text, tool_call

START = {"type": "message_start", "message": {
    "id": "m", "type": "message", "role": "assistant", "model": "m", "content": [], "stop_reason": None,
    "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 0}}}


def _sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _pieces(*pieces):
    return [START, {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}] + [
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p}} for p in pieces]


END = [{"type": "content_block_stop", "index": 0},
       {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 7}},
       {"type": "message_stop"}]
WHOLE = {**START["message"], "content": [{"type": "text", "text": "תשובה שלמה"}], "stop_reason": "end_turn"}


def _claude(answer):
    """The real SDK over a pretend network. `answer(streaming)` gives each response."""
    asked = []

    def handle(request):
        streaming = json.loads(request.content).get("stream", False)
        asked.append(streaming)
        return answer(streaming)

    client = anthropic.Anthropic(api_key="x", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    return client, asked


def _call(client, on_text):
    return claude_client._call_claude(
        client, on_text=on_text, model="m", max_tokens=10, messages=[{"role": "user", "content": "היי"}])


def _stream(body):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def test_the_text_grows_and_the_final_message_is_whole():
    seen = []
    client, asked = _claude(lambda _: _stream(_sse(*_pieces("שלום", " עולם"), *END)))
    response = _call(client, seen.append)
    assert seen == ["שלום", "שלום עולם"] and asked == [True]
    assert claude_client._text_of(response) == "שלום עולם" and response.usage.output_tokens == 7


class _Cut(httpx.SyncByteStream):
    def __iter__(self):
        yield _sse(*_pieces("חצי"))
        raise httpx.RemoteProtocolError("peer closed connection")


@pytest.mark.parametrize("broken", [
    lambda: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Cut()),
    lambda: _stream(_sse(*_pieces("חצי"), {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})),
], ids=["cut off", "overloaded"])
def test_an_answer_that_breaks_in_the_middle_is_asked_again(broken):
    seen = []
    client, asked = _claude(lambda streaming: broken() if streaming else httpx.Response(200, json=WHOLE))
    assert claude_client._text_of(_call(client, seen.append)) == "תשובה שלמה"
    assert asked == [True, False] and seen == ["חצי", ""]  # what was shown is taken back


def test_a_refused_call_is_not_repeated():
    client, asked = _claude(lambda _: httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "x"}}))
    with pytest.raises(claude_client.ClaudeUnavailableError):
        _call(client, lambda _: None)
    assert asked == [True]


def test_no_database_connection_is_held_while_claude_thinks(session, make_user):
    user_id = make_user().id
    session.commit()
    before, held = engine.pool.checkedout(), []

    class Watching(FakeClient):
        def create(self, **kwargs):
            held.append(engine.pool.checkedout() - before)
            return super().create(**kwargs)

    client = Watching([tool_call(), text("הנה")])
    with patch.object(claude_client, "_client", return_value=client), Session(engine) as turn:
        reply, tools = claude_client.chat_with_coach(turn, turn.get(User, user_id), "מה המצב?")
    assert reply == "הנה" and tools == {"get_training_goal"}
    assert held == [0, 0]


def test_a_turn_that_ran_long_stops_using_tools_and_answers(session, make_user, monkeypatch):
    monkeypatch.setattr(claude_client, "TURN_ROUNDS_SECONDS", 0)
    client = FakeClient([tool_call(), text("סיכום")])
    with patch.object(claude_client, "_client", return_value=client):
        reply, _ = claude_client.chat_with_coach(session, make_user(), "תבנה לי שבוע")
    assert reply == "סיכום" and client.calls[-1]["tool_choice"] == {"type": "none"}
    assert all(30 <= c["timeout"] <= 120 for c in client.calls)


def test_words_on_the_way_to_a_tool_are_taken_back(session, make_user):
    seen, answers = [], [tool_call(), text("הנה התשובה")]

    def fake(client, on_text=None, **kwargs):
        on_text("רגע, בודק")
        return answers.pop(0)

    with patch.object(claude_client, "_client"), patch.object(claude_client, "_call_claude", side_effect=fake):
        claude_client.chat_with_coach(session, make_user(), "מה המצב?", on_text=seen.append)
    assert seen == ["רגע, בודק", "", "רגע, בודק"]


def test_the_page_reads_what_was_written_and_it_expires():
    job = str(uuid.uuid4())
    live = live_answer.LiveAnswer(job)
    assert live_answer.read(job) == ""
    live("שלום")
    live("שלום עולם")  # too soon after the last write
    assert live_answer.read(job) == "שלום"
    assert 0 < _redis().ttl(live_answer._key(job)) <= live_answer.TTL_SECONDS
    live("")
    assert live_answer.read(job) == ""


def test_a_redis_that_is_down_does_not_stop_the_answer():
    with patch.object(live_answer, "_redis", side_effect=ConnectionError):
        live_answer.LiveAnswer("x")("שלום")


def test_the_job_shows_the_text_only_to_its_owner(monkeypatch):
    from fastapi import HTTPException

    from app.routers import chat
    from app.tasks import web_coach_turn_task

    job = str(uuid.uuid4())
    _redis().set(chat._job_key(job), 7, ex=60)

    def turn(user_id, text, channel, on_text):
        on_text("חלק")
        assert chat.job(job, user_id=7) == {"state": "pending", "text": "חלק"}
        with pytest.raises(HTTPException):
            chat.job(job, user_id=8)
        return "חלק שלם", set()

    monkeypatch.setattr("app.services.coach_turn.run_coach_turn", turn)
    monkeypatch.setattr(chat, "AsyncResult", lambda *a, **k: SimpleNamespace(successful=lambda: False, failed=lambda: False))
    web_coach_turn_task.apply(args=[7, "היי"], task_id=job).get()
