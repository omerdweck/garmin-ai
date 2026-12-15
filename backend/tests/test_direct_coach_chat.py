"""
Typing in the bot talks to the coach directly - no "chat mode" button first.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.bot import coach
from app.bot.common import CHAT_KEYBOARD, CHAT_MODE_KEY, MAIN_KEYBOARD
from app.core.config import settings


def _update(text="איך ישנתי?"):
    message = SimpleNamespace(text=text, reply_text=AsyncMock())
    return SimpleNamespace(message=message, effective_chat=SimpleNamespace(id=1))


def _context(chat_mode=None):
    data = {} if chat_mode is None else {CHAT_MODE_KEY: chat_mode}
    return SimpleNamespace(user_data=data)


@pytest.fixture
def coach_ready(monkeypatch):
    monkeypatch.setattr(type(settings), "is_claude_configured", property(lambda self: True))
    with patch.object(coach, "_require_active", new=AsyncMock(return_value=7)), patch.object(
        coach, "run_coach_turn", new=AsyncMock()
    ) as turn:
        yield turn


@pytest.mark.parametrize("chat_mode", [None, False, True])
def test_typed_text_goes_to_the_coach_in_any_mode(coach_ready, chat_mode):
    update = _update()
    asyncio.run(coach.talk_to_coach(update, _context(chat_mode)))
    coach_ready.assert_awaited_once()
    assert coach_ready.await_args.args[2].endswith("איך ישנתי?")
    update.message.reply_text.assert_not_awaited()  # no "press the chat button" nudge


def test_an_unlinked_chat_still_does_not_reach_the_coach(monkeypatch):
    monkeypatch.setattr(type(settings), "is_claude_configured", property(lambda self: True))
    with patch.object(coach, "_require_active", new=AsyncMock(return_value=None)), patch.object(
        coach, "run_coach_turn", new=AsyncMock()
    ) as turn:
        asyncio.run(coach.talk_to_coach(_update(), _context()))
    turn.assert_not_awaited()


@pytest.mark.parametrize("chat_mode, keyboard", [(None, MAIN_KEYBOARD), (True, CHAT_KEYBOARD)])
def test_the_menu_stays_unless_chat_mode_hides_it(chat_mode, keyboard):
    update = _update()
    with patch.object(coach.coach_turn, "run_coach_turn", return_value=("שלום", set())), patch.object(
        coach, "_find_user", return_value=SimpleNamespace(id=7)
    ), patch.object(coach, "_keep_typing", new=AsyncMock()), patch.object(coach, "_reply", new=AsyncMock()) as reply:
        asyncio.run(coach.run_coach_turn(update, _context(chat_mode), "היי"))
    assert reply.await_args.kwargs["reply_markup"] is keyboard
