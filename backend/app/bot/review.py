"""The change proposed on Saturday, and the athlete's answer."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from sqlmodel import Session

from app.bot.common import _require_active
from app.db.session import engine
from app.services import program_view, program_review


async def on_review_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = await _require_active(update)
    parts = (query.data or "").split(":")
    if user_id is None or len(parts) != 3 or not parts[2].isdigit():
        return
    with Session(engine) as session:
        if parts[1] == "ok":
            left = program_review.accept(session, user_id, int(parts[2]))
            text = None if left is None else program_view.accepted_text(left)
        else:
            text = program_view.KEPT_TEXT if program_review.keep(session, user_id, int(parts[2])) else None
    await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💬 לדבר על זה", callback_data="talk:start")]]))
    await query.message.reply_text(text or program_view.CLOSED_TEXT)
