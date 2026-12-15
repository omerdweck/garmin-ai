"""
"💡 משוב והצעות" in ⚙️ settings, and /feedback: a member tells the owner
about a bug or an idea.

Two taps and a message: pick a kind, type it, done. The typed text is caught
by on_feedback_text, which runs in a handler group before the forms and the
coach (bot/application.py), so the message is never sent to Claude. Waiting
for it is kept in user_data; a menu button or "ביטול" ends the wait.
"""

import logging

from sqlmodel import Session
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationHandlerStop, ContextTypes

from app.bot.common import MENU_BUTTONS, _find_user
from app.db.session import engine
from app.models.feedback import CATEGORIES
from app.services import feedback

logger = logging.getLogger(__name__)

FEEDBACK_KEY = "feedback"
CALLBACK_PREFIX = "feedback"

INTRO = (
    "💡 משוב והצעות\n\n"
    "מצאת באג? יש לך רעיון לשיפור? כל מה שתכתוב כאן מגיע ישירות למפתח, "
    "והתשובה תגיע אליך לכאן ולאתר.\n\n"
    "על מה תרצה לכתוב?"
)


def category_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(feedback.LABELS[c], callback_data=f"{CALLBACK_PREFIX}:cat:{c}") for c in CATEGORIES],
            [InlineKeyboardButton("ביטול", callback_data=f"{CALLBACK_PREFIX}:cancel")],
        ]
    )


async def feedback_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/feedback and the settings button: the same first step."""
    with Session(engine) as session:
        if _find_user(session, update.effective_chat.id) is None:
            await update.effective_chat.send_message("כדי לשלוח משוב צריך קודם להצטרף. שלח /start.")
            return
    context.user_data.pop(FEEDBACK_KEY, None)
    await update.effective_chat.send_message(INTRO, reply_markup=category_keyboard())


async def on_feedback_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    parts = query.data.split(":")
    if parts[1] == "start":
        await feedback_command(update, context)
        return
    if parts[1] == "cancel":
        context.user_data.pop(FEEDBACK_KEY, None)
        await query.edit_message_text("בוטל. אפשר לחזור לזה מתי שתרצה מ־⚙️ הגדרות.")
        return
    if parts[1] == "cat" and len(parts) == 3 and parts[2] in CATEGORIES:
        context.user_data[FEEDBACK_KEY] = {"category": parts[2]}
        await query.edit_message_text(
            f"{feedback.LABELS[parts[2]]}\n\nכתוב עכשיו את ההודעה, בהודעה אחת (עד 2000 תווים).",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("ביטול", callback_data=f"{CALLBACK_PREFIX}:cancel")]]
            ),
        )


async def on_feedback_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Catches the typed feedback. Returns quietly when nothing is waiting, so the next group gets the text."""
    waiting = context.user_data.get(FEEDBACK_KEY)
    if not waiting:
        return
    text = update.message.text
    if text in MENU_BUTTONS:
        # A menu tap is "I'm done here", as in the other forms.
        context.user_data.pop(FEEDBACK_KEY, None)
        return

    with Session(engine) as session:
        user = _find_user(session, update.effective_chat.id)
        if user is None:
            context.user_data.pop(FEEDBACK_KEY, None)
            return
        try:
            item = feedback.submit(session, user.id, "bot", waiting["category"], text, "bot")
        except feedback.FeedbackError as err:
            if str(err) == feedback.TOO_MANY:
                context.user_data.pop(FEEDBACK_KEY, None)
            await update.message.reply_text(f"⚠️ {err}")
            raise ApplicationHandlerStop
        alert = feedback.notice(session, item)

    context.user_data.pop(FEEDBACK_KEY, None)
    from app.tasks import admin_notice_task

    admin_notice_task.delay(alert, "feedback")
    await update.message.reply_text("🙏 תודה! ההודעה נשלחה. כשתהיה תשובה, היא תגיע אליך לכאן.")
    raise ApplicationHandlerStop
