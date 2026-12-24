"""
The website's coach conversation, echoed into the member's Telegram chat.

There is one conversation per member (chat_message has no channel split), so
what is said on the website belongs in the bot too. A bot can't post as the
member, so the question appears as the bot quoting it ("🌐 שאלת באתר"),
followed by the coach's answer and the same proposal buttons the bot shows
after its own turns. Pressing them in Telegram acts on the same rows the
website's cards act on, so neither channel can approve something twice.

The other direction needs no echo: the website reads the shared history and
polls it for new lines.

Best effort by design: a Telegram failure is logged and never fails the
website's turn, which has already been answered and saved.
"""

import logging
from datetime import datetime

from sqlmodel import Session, col, select

from app.core.telegram_client import send_telegram_message
from app.db.session import engine
from app.models.user import User
from app.models.workout import STATUS_DRAFT, StoredWorkout

logger = logging.getLogger(__name__)

# Telegram refuses messages over 4096 characters; a question from the
# website is capped well below that, but its quote gets a margin anyway.
QUOTE_LIMIT = 3500


def _chat_of(user_id: int) -> int | None:
    with Session(engine) as session:
        user = session.get(User, user_id)
        return user.telegram_chat_id if user is not None else None


def echo_question(user_id: int, text: str, where: str = "🌐 שאלת באתר") -> None:
    """Sent as the turn starts, so the bot shows the question while the coach thinks."""
    chat_id = _chat_of(user_id)
    if chat_id is None:
        return
    quoted = text if len(text) <= QUOTE_LIMIT else text[:QUOTE_LIMIT] + "…"
    try:
        # Plain text: it's the member's own words, not our Markdown.
        send_telegram_message(chat_id, f"{where}:\n{quoted}", markdown=False)
    except Exception:
        logger.warning("Could not echo a website question to Telegram for user %s", user_id, exc_info=True)


def echo_answer(user_id: int, reply: str, tools_used: set[str], started: datetime) -> None:
    """The coach's answer and, as in the bot, a card for anything it just proposed."""
    chat_id = _chat_of(user_id)
    if chat_id is None:
        return
    try:
        send_telegram_message(chat_id, reply)
        for text, keyboard in _proposals(user_id, tools_used, started):
            send_telegram_message(chat_id, text, reply_markup=keyboard)
    except Exception:
        logger.warning("Could not echo a website answer to Telegram for user %s", user_id, exc_info=True)


def echo_card_result(user_id: int, message: str) -> None:
    """A proposal answered on the website; its twin card in the bot now just says so when pressed."""
    chat_id = _chat_of(user_id)
    if chat_id is None:
        return
    try:
        send_telegram_message(chat_id, f"🌐 באתר: {message}")
    except Exception:
        logger.warning("Could not echo a website card to Telegram for user %s", user_id, exc_info=True)


def _proposals(user_id: int, tools_used: set[str], started: datetime) -> list:
    """The same cards bot/coach.py shows after a turn, built by the same functions."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    from app.bot.schedule import proposal_keyboard, proposal_summary
    from app.bot.workouts import WorkoutNotFound, _render
    from app.services.workouts import latest_proposal_since, proposal_rows

    cards = []
    with Session(engine) as session:
        user = session.get(User, user_id)
        if "build_workout" in tools_used:
            rows = session.exec(
                select(StoredWorkout)
                .where(
                    StoredWorkout.user_id == user_id,
                    StoredWorkout.status == STATUS_DRAFT,
                    StoredWorkout.created_at >= started,
                    StoredWorkout.proposal_id.is_(None),
                )
                .order_by(col(StoredWorkout.id))
            ).all()
            for row in rows:
                try:
                    _, _, _, text, keyboard = _render(session, user, row.id)
                except WorkoutNotFound:
                    continue
                cards.append((text, keyboard))
        if "build_week" in tools_used:
            proposal_id = latest_proposal_since(session, user_id, started)
            if proposal_id is not None:
                rows = proposal_rows(session, user_id, proposal_id)
                cards.append((proposal_summary(rows), proposal_keyboard(proposal_id, rows, user)))
    if "set_training_plan" in tools_used:
        cards.append(
            (
                "התוכנית הזו עדיין *לא* נכנסה למעקב.\nאפשר לבקש שינויים, או לאשר אותה 👇",
                InlineKeyboardMarkup(
                    [[
                        InlineKeyboardButton("✅ אישור התוכנית", callback_data="plan:approve"),
                        InlineKeyboardButton("🗑 לא, תודה", callback_data="plan:discard"),
                    ]]
                ),
            )
        )
    return cards
