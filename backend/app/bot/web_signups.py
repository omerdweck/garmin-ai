"""
The owner's side of a website signup: approve or reject it from the bot.

Same gate as a Telegram join request (bot/onboarding.on_join_decision), for
someone who arrived through the website. The request message is sent by the
worker (app.tasks.notify_admin_of_web_signup_task) once the person has
verified their email address; the buttons on it land here.

Plain text, not Markdown: the name is whatever the requester typed, and a
stray `_` or `*` in it would break the formatting - or the whole message.
"""

import logging

from sqlmodel import Session
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from app.core.config import settings
from app.db.session import engine
from app.models.web_auth import WebSignup
from app.services import web_auth, web_emails

logger = logging.getLogger(__name__)

CALLBACK_PREFIX = "web_signup"


def signup_request_text(signup: WebSignup, waiting: int) -> str:
    return (
        "🌐 בקשת הצטרפות חדשה מהאתר\n\n"
        f"שם: {signup.display_name}\n"
        f"מייל: {signup.email} (מאומת)\n"
        f"מזהה בקשה: {signup.id}\n\n"
        f"ממתינות מהאתר: {waiting}\n"
        "⚠️ השם נבחר על ידי המבקש. המייל הוא מה שאומת. אשר רק אם אתה מזהה."
    )


def signup_decision_keyboard(signup_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("✅ אשר", callback_data=f"{CALLBACK_PREFIX}:approve:{signup_id}"),
            InlineKeyboardButton("❌ דחה", callback_data=f"{CALLBACK_PREFIX}:reject:{signup_id}"),
        ]]
    )


def queue_email(message: web_emails.Email) -> None:
    from app.tasks import send_email_task

    send_email_task.delay(message.to, message.subject, message.body)


async def on_web_signup_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner-only, like on_join_decision: anyone else pressing a forged button gets nothing."""
    query = update.callback_query
    if not settings.is_admin_configured or update.effective_chat.id != settings.admin_chat_id:
        await query.answer()
        logger.warning("Ignoring web signup decision from non-admin chat %s", update.effective_chat.id)
        return

    await query.answer()
    try:
        _, action, raw_id = query.data.split(":", 2)
        signup_id = int(raw_id)
    except ValueError:
        return
    approved = action == "approve"

    with Session(engine) as session:
        decision = web_auth.decide_signup(session, signup_id, approved)
        if decision is None:
            await query.edit_message_text("הבקשה הזו כבר טופלה או לא קיימת.")
            return
        signup = decision.signup
        email, name = signup.email, signup.display_name

    if decision.full:
        # Left pending, buttons and all: it can be approved once there is room.
        await query.message.reply_text(
            f"⚠️ אין מקום: הגעת ל־{settings.max_users} משתמשים. הבקשה של {name} נשארת ממתינה."
        )
        return

    await query.edit_message_text(f"{'✅ אושר' if approved else '❌ נדחה'} (אתר): {name} · {email}")
    queue_email(web_emails.signup_approved(email, name) if approved else web_emails.signup_rejected(email, name))
