"""
Text people choose (a name, an address, a workout's name) inside Telegram
messages and emails: it must not change the message, stop it from arriving,
or add a header to a mail.
"""

import asyncio
from contextlib import contextmanager
from email import message_from_bytes, policy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest

from app.bot import admin as bot_admin
from app.bot import common, onboarding, workouts
from app.core import email as mail
from app.core.config import settings
from app.models.workout import STATUS_DRAFT, StoredWorkout
from app.services import web_emails

NAMES = ["Dana_Levi", "*", "`", "[", "a_b*c`d[e", "[לחץ כאן](https://example.com)"]


def _telegram(sent):
    """Refuses unbalanced legacy Markdown, as Telegram does."""
    async def send(*args, parse_mode=None, **kwargs):
        text = kwargs.get("text") or [a for a in args if isinstance(a, str)][0]
        if parse_mode == "Markdown":
            rest = text
            while rest:
                char, rest = rest[0], rest[1:]
                if char in "*_`":
                    if char not in rest:
                        raise BadRequest("Can't parse entities")
                    rest = rest.split(char, 1)[1]
                elif char == "[" and "]" not in rest:
                    raise BadRequest("Can't parse entities")
        sent.append((text, parse_mode))
    return AsyncMock(side_effect=send)


def _update(send, data=None, chat_id=77):
    message = SimpleNamespace(reply_text=send, chat_id=chat_id, chat=SimpleNamespace(send_message=send))
    query = SimpleNamespace(data=data, answer=AsyncMock(), edit_message_text=send,
                            edit_message_reply_markup=AsyncMock(), message=message)
    chat = SimpleNamespace(id=chat_id, send_message=send)
    return SimpleNamespace(callback_query=query, effective_chat=chat, message=message)


@contextmanager
def _session_of(session, *modules):
    fake = MagicMock()
    fake.return_value.__enter__.return_value = session
    fake.return_value.__exit__.return_value = False
    with patch.multiple(modules[0], Session=fake):
        if len(modules) == 1:
            yield
        else:
            with _session_of(session, *modules[1:]):
                yield


@pytest.mark.parametrize("name", NAMES)
def test_a_workouts_name_never_stops_the_edit_button(session, make_user, name):
    me = make_user(telegram_chat_id=77)
    row = StoredWorkout(user_id=me.id, sport="running", name=name, spec={}, status=STATUS_DRAFT)
    sent, context = [], SimpleNamespace(user_data={})
    with _session_of(session, workouts), \
            patch.object(workouts, "_require_active", AsyncMock(return_value=me.id)), \
            patch.object(workouts, "_render", return_value=(row, SimpleNamespace(sport="running"), None, "", None)):
        asyncio.run(workouts.on_workout_action(_update(_telegram(sent), "wk:edit:5"), context))
    assert len(sent) == 1 and name in sent[0][0]


@pytest.mark.parametrize("name", NAMES)
def test_a_requesters_name_never_stops_the_decision(session, monkeypatch, name):
    monkeypatch.setattr(settings, "admin_chat_id", 77)
    monkeypatch.setattr(settings, "telegram_bot_token", "test")
    sent, told = [], []
    context = SimpleNamespace(bot=SimpleNamespace(send_message=_telegram(told)))
    with _session_of(session, onboarding), \
            patch.object(onboarding, "decide", return_value=SimpleNamespace(display_name=name)):
        asyncio.run(onboarding.on_join_decision(_update(_telegram(sent), "join:approve:123"), context))
    assert len(sent) == 1 and name in sent[0][0]
    assert sent[0][1] is None, "a requester's name must not be read as Markdown: it could be a link"
    assert len(told) == 1, "the person who was approved must hear about it"


@pytest.mark.parametrize("name", NAMES)
def test_the_owners_list_of_requests_always_arrives(session, monkeypatch, name):
    monkeypatch.setattr(settings, "admin_chat_id", 77)
    sent = []
    with _session_of(session, bot_admin), \
            patch.object(bot_admin, "format_pending_requests", return_value=f"*{name}* · @x_y"):
        asyncio.run(bot_admin.admin(_update(_telegram(sent)), SimpleNamespace(args=["requests"])))
    assert len(sent) == 1 and name in sent[0][0]


def test_the_coachs_free_text_falls_back_to_plain():
    sent = []
    asyncio.run(common._reply(_update(_telegram(sent)), "קצב 5:00 *חזק"))
    assert sent == [("קצב 5:00 *חזק", None)]


# ---- email ------------------------------------------------------------------------

@pytest.fixture
def smtp(monkeypatch):
    for key, value in {"smtp_host": "localhost", "smtp_port": 1, "smtp_username": "me@example.com",
                       "smtp_app_password": "x", "smtp_from_email": "me@example.com"}.items():
        monkeypatch.setattr(settings, key, value)
    with patch.object(mail.smtplib, "SMTP") as server:
        yield server


EVIL = "דנה\r\nBcc: victim@example.com\r\n\r\n<script>alert(1)</script>"


@pytest.mark.parametrize("build", [web_emails.signup_approved, web_emails.signup_rejected])
def test_a_name_adds_no_header_and_stays_text(smtp, build):
    message = build("dana@example.com", EVIL)
    mail.send_email(message.to, message.subject, message.body)
    sent = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
    parsed = message_from_bytes(sent.as_bytes(), policy=policy.default)
    assert parsed["Bcc"] is None and parsed["To"] == "dana@example.com"
    assert parsed.get_content_type() == "text/plain"


@pytest.mark.parametrize("to, subject", [("a@example.com\r\nBcc: b@example.com", "x"), ("a@example.com", "x\nBcc: b@example.com")])
def test_a_line_break_in_a_header_is_refused(smtp, to, subject):
    with pytest.raises(ValueError):
        mail.send_email(to, subject, "body")
    smtp.return_value.__enter__.return_value.send_message.assert_not_called()


def test_a_silent_mail_server_does_not_hold_the_worker(smtp):
    mail.send_email("a@example.com", "x", "body")
    assert smtp.call_args.kwargs.get("timeout")
