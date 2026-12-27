"""The program the coach proposed, and its one approval."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from sqlmodel import Session

from app.bot.common import _find_user, _reply, _require_active
from app.db.session import engine
from app.services import program_view, training_program


def program_keyboard(program_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ מאשר", callback_data=f"prog:ok:{program_id}"),
        InlineKeyboardButton("🗑 לא מתאים", callback_data=f"prog:no:{program_id}"),
    ]])


async def show_program_proposal(update: Update, chat_id: int) -> None:
    with Session(engine) as session:
        user = _find_user(session, chat_id)
        row = training_program.proposed(session, user.id) if user else None
        if row is None:
            return
        text, keyboard = program_view.describe(row), program_keyboard(row.id)
    await _reply(update, text, reply_markup=keyboard)


async def on_program_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = await _require_active(update)
    parts = (query.data or "").split(":")
    if user_id is None or len(parts) != 3 or not parts[2].isdigit():
        return
    with Session(engine) as session:
        if parts[1] == "ok":
            done = training_program.approve(session, user_id, int(parts[2])) is not None
            text = "✅ יוצאים לדרך. השבוע הראשון כבר ב🗓 לו״ז אימונים שבועי."
        else:
            done = training_program.reject(session, user_id, int(parts[2]))
            text = "🗑 ההצעה בוטלה. אפשר לכתוב לי מה לשנות."
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(text if done else "ההצעה הזו כבר לא ממתינה. אפשר לבקש ממני תוכנית חדשה.")
