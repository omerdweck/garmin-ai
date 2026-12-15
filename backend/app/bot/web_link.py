"""
One account, both doors: joining a Telegram chat and a website login.

From the bot to the website (a Telegram member wants to use the site):
  /website, or ⚙️ settings -> a one-time link to the member's own chat. The
  page asks for an email and password, the address is verified, and the
  same account can now log in on the website (services/web_auth.start_link).
  Then the bot says so here, with a button to undo it if it wasn't them.

From the website to the bot (a website member presses "continue in Telegram"):
  t.me/<bot>?start=w_<code> -> /start with that code lands in
  offer_web_link: the bot names the account and asks before it joins this
  chat to it. Asking matters: a link passed to someone else must not quietly
  put their Telegram - and their conversation with the coach - inside the
  sender's account.

Either way it is one User row, so the coach's memory, the conversation and
every number are the same in both places.
"""

import logging

from sqlmodel import Session
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from app.bot.common import MAIN_KEYBOARD, _find_user
from app.core.config import settings
from app.db.session import engine
from app.services import web_auth
from app.services.account_lifecycle import get_account

logger = logging.getLogger(__name__)

CALLBACK_PREFIX = "weblink"


def _site() -> str:
    return settings.miniapp_url.rstrip("/") + "/"


# --- bot -> website ------------------------------------------------------------

async def website_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/website, and the button in ⚙️ settings."""
    if update.callback_query:
        await update.callback_query.answer()
    chat = update.effective_chat

    with Session(engine) as session:
        user = _find_user(session, chat.id)
        if user is None or not user.is_active:
            await chat.send_message("עדיין לא התחלנו - שלח /start 🔗")
            return
        existing_email = user.email if user.hashed_password else None
        token = None if existing_email else web_auth.issue_link_token(session, user.id)

    if existing_email:
        await chat.send_message(
            f"🌐 כבר יש לך כניסה לאתר, עם המייל {existing_email}.\n\n"
            "שכחת את הסיסמה? בעמוד ההתחברות לחץ \"שכחתי סיסמה\".",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🌐 לאתר", url=_site())]]),
        )
        return

    await chat.send_message(
        "🌐 *כניסה לאתר*\n\n"
        "באתר תראה את אותו דשבורד ותוכל להמשיך את אותה שיחה עם המאמן - "
        "גם בלי טלגרם, מכל דפדפן.\n\n"
        "לחץ על הכפתור, בחר מייל וסיסמה, ואשר את המייל שנשלח אליך.\n\n"
        f"⏳ הקישור אישי, תקף ל־{int(web_auth.LINK_LIFETIME.total_seconds() // 60)} דקות ועובד פעם אחת. "
        "אל תעביר אותו לאף אחד.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🌐 הוספת כניסה לאתר", url=f"{_site()}?link={token}")]]
        ),
    )


def undo_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🚫 זה לא אני - בטל את הכניסה לאתר", callback_data=f"{CALLBACK_PREFIX}:undo")]]
    )


def web_login_added_text(email: str) -> str:
    """Sent by the worker once the address is verified (app.tasks.notify_user_of_web_login_task)."""
    return (
        "🌐 נוספה לחשבון שלך כניסה לאתר.\n\n"
        f"מייל: {email}\n"
        f"מעכשיו אפשר להתחבר גם ב־{_site()} - אותם נתונים ואותה שיחה עם המאמן.\n\n"
        "לא אתה ביקשת? לחץ על הכפתור והכניסה לאתר תוסר מיד."
    )


async def on_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    with Session(engine) as session:
        user = _find_user(session, query.message.chat_id)
        removed = user is not None and web_auth.undo_link(session, user.id)
    if removed:
        await query.edit_message_text(
            "✅ הכניסה לאתר הוסרה, וכל הדפדפנים שהיו מחוברים נותקו.\n"
            "החשבון בטלגרם והנתונים שלך לא השתנו."
        )
    else:
        await query.edit_message_text("אין כרגע כניסה לאתר בחשבון הזה.")


# --- website -> bot ------------------------------------------------------------

def is_web_link(args: list[str]) -> bool:
    return bool(args) and args[0].startswith(web_auth.WEB_LINK_PREFIX)


async def offer_web_link(update: Update, start_param: str) -> None:
    """/start w_<code>: ask before joining this chat to the website account."""
    chat = update.effective_chat
    with Session(engine) as session:
        target = web_auth.peek_web_link(session, start_param)
        current = _find_user(session, chat.id)
        target_id, target_email = (target.id, target.email) if target else (None, None)
        current_id = current.id if current else None

    if target_id is None:
        await chat.send_message(
            "⚠️ הקישור מהאתר לא תקף או שפג תוקפו.\nחזור לאתר ולחץ שוב על \"המשך בטלגרם\"."
        )
        return
    if current_id == target_id:
        await chat.send_message("✅ הטלגרם הזה כבר מחובר לחשבון שלך באתר.", reply_markup=MAIN_KEYBOARD)
        return
    if current_id is not None:
        await chat.send_message(
            "⚠️ הטלגרם הזה כבר שייך לחשבון אחר אצלנו, אז אי אפשר לחבר אותו לחשבון מהאתר."
        )
        return

    # The code rides in the "yes" button: it fits Telegram's 64 bytes, and
    # this chat is where it was opened anyway.
    await chat.send_message(
        f"🔗 לחבר את הטלגרם הזה לחשבון שלך באתר?\n\nחשבון: {target_email}\n\n"
        "אחרי החיבור, השיחה עם המאמן והנתונים יהיו זהים בטלגרם ובאתר.\n"
        "לא אתה פתחת את הקישור? לחץ \"לא\".",
        reply_markup=InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("✅ כן, לחבר", callback_data=f"{CALLBACK_PREFIX}:join:{start_param}"),
                InlineKeyboardButton("❌ לא", callback_data=f"{CALLBACK_PREFIX}:no"),
            ]]
        ),
    )


async def on_join(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    start_param = query.data.split(":", 2)[2]
    with Session(engine) as session:
        outcome, user = web_auth.accept_web_link(session, start_param, query.message.chat_id)
        garmin_ready = user is not None and outcome == web_auth.WEB_LINK_OK and _garmin_ready(session, user)

    if outcome == web_auth.WEB_LINK_ALREADY:
        await query.edit_message_text("✅ הטלגרם הזה כבר מחובר לחשבון שלך.")
        return
    if outcome == web_auth.WEB_LINK_CHAT_TAKEN:
        await query.edit_message_text("⚠️ אי אפשר לחבר: הטלגרם הזה, או החשבון, כבר מחוברים למישהו אחר.")
        return
    if outcome != web_auth.WEB_LINK_OK:
        await query.edit_message_text("⚠️ הקישור לא תקף או שפג תוקפו. חזור לאתר ולחץ שוב על \"המשך בטלגרם\".")
        return

    await query.edit_message_text("✅ מחובר! מעכשיו זה אותו חשבון בטלגרם ובאתר, עם אותה שיחה עם המאמן.")
    if garmin_ready:
        await query.message.chat.send_message("אפשר לכתוב לי כאן כל שאלה, או לבחור מהתפריט 👇", reply_markup=MAIN_KEYBOARD)
    else:
        await query.message.chat.send_message("עכשיו נחבר את Garmin, וזה הכל: שלח /start 🔗")


async def on_no(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("בסדר, לא חיברתי כלום.")


def _garmin_ready(session: Session, user) -> bool:
    account = get_account(session, user.id)
    return account is not None and account.disconnected_at is None

