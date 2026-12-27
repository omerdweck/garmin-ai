"""
Free-form conversation with the AI coach, and entering/leaving chat mode.

Moved verbatim from the former single-file app/bot.py.
"""
import asyncio
import logging

from sqlmodel import Session
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction
from telegram.ext import (
    ContextTypes,
)

from app.bot_concurrency import coach_executor
from app.core.claude_client import (
    ClaudeAuthError,
    ClaudeNotConfiguredError,
    ClaudeOutOfCreditError,
    ClaudeUnavailableError,
)
from app.core.config import settings
from app.db.session import engine
# Aliased: activity_view exports a type_label too, and a bare import of both
# silently left whichever came last in force.
from app.services.usage_limits import QuotaExceeded
from app.models.chat_message import CHANNEL_TELEGRAM
from app.services import coach_turn
from app.bot.calories import CALORIE_KEY
from app.bot.common import CHAT_KEYBOARD, CHAT_MODE_KEY, MAIN_KEYBOARD, _find_user, _reply, _require_active
from app.bot.manual_activity import MANUAL_KEY
from app.bot.program import show_program_proposal
from app.bot.schedule import show_week_proposal
from app.bot.workouts import BUILDER_KEY, show_new_workouts, with_free_day
from app.core import clock

logger = logging.getLogger(__name__)



async def enter_chat_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Explicit opt-in to free typing. Outside this mode typed text isn't sent
    anywhere, so the buttons stay the only way to interact - which is what
    keeps the bot predictable (and stops questions being typed at a coach
    that isn't connected yet).
    """
    if await _require_active(update) is None:
        return

    if not settings.is_claude_configured:
        # Don't put the user into a mode that can't answer them.
        await update.message.reply_text(
            "🤖 *המאמן החכם עדיין לא מחובר*\n\n"
            "חסר מפתח API - ברגע שיחובר תוכל לשוחח כאן חופשי על הנתונים שלך.\n"
            "בינתיים כל הכפתורים האחרים עובדים 👍",
            parse_mode="Markdown",
        )
        return

    context.user_data[CHAT_MODE_KEY] = True
    await update.message.reply_text(
        "💬 *נכנסת למצב שיחה*\n\n"
        "עכשיו אפשר לכתוב לי חופשי ואענה על סמך הנתונים האמיתיים שלך.\n\n"
        "דוגמאות:\n"
        "• _איך ישנתי השבוע?_\n"
        "• _כמה כדאי לי לרוץ מחר?_\n"
        "• _מה זה VO₂ max ומה המצב שלי?_\n"
        "• _תבנה לי תוכנית אימונים ל-10 ק\"מ_\n"
        "• _למה אני מרגיש עייף?_\n\n"
        "💡 לא חייבים את הכפתור הזה: אפשר תמיד פשוט לכתוב לי, גם מהתפריט.\n"
        "לחזרה לתפריט - לחץ ⬅️ חזרה לתפריט",
        parse_mode="Markdown",
        reply_markup=CHAT_KEYBOARD,
    )


async def exit_chat_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data[CHAT_MODE_KEY] = False
    await update.message.reply_text("חזרת לתפריט 👇", reply_markup=MAIN_KEYBOARD)


async def show_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Explicit way to get the button menu back. Telegram only changes a
    chat's keyboard when a message carries a new one, so a user whose
    keyboard predates these buttons (or who hid it) needs some command
    that re-sends it - and /start is the wrong tool once already linked.
    """
    context.user_data[CHAT_MODE_KEY] = False
    # Also the escape hatch from a half-finished manual entry. Commands skip
    # the text handler entirely, so without clearing the draft here it would
    # sit in memory and swallow the next thing the user typed.
    context.user_data.pop(MANUAL_KEY, None)
    context.user_data.pop(CALORIE_KEY, None)
    context.user_data.pop(BUILDER_KEY, None)
    await update.message.reply_text("👇 הנה התפריט", reply_markup=MAIN_KEYBOARD)


# --------------------------------------------------------------------------
# Free-form chat with the AI coach
# --------------------------------------------------------------------------


async def _keep_typing(chat) -> None:
    """
    Holds the "typing…" indicator up for as long as the caller needs.

    Telegram expires a chat action after roughly five seconds, so showing
    it for the length of a real answer means re-sending it on a timer.
    Cancelled by the caller once the reply is ready; a failure to send
    (network blip) must never take down the answer itself, so it's
    swallowed.
    """
    try:
        while True:
            try:
                await chat.send_action(ChatAction.TYPING)
            except Exception:
                logger.debug("typing indicator failed", exc_info=True)
            await asyncio.sleep(4)
    except asyncio.CancelledError:
        pass


async def talk_to_coach(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles typed text: anything typed goes straight to the coach, as on the
    website - no need to enter chat mode first. Menu taps and the step-by-step
    flows (manual entry, calories, the workout builder) are caught by their
    own handlers before this one, so only real questions arrive here.
    Chat mode still exists for whoever wants the menu out of the way.
    """
    if await _require_active(update) is None:
        context.user_data[CHAT_MODE_KEY] = False
        return

    if not settings.is_claude_configured:
        context.user_data[CHAT_MODE_KEY] = False
        await update.message.reply_text(
            "🤖 המאמן החכם עדיין לא מחובר (חסר מפתח API).",
            reply_markup=MAIN_KEYBOARD,
        )
        return

    await run_coach_turn(update, context, with_free_day(context, update.message.text))


async def run_coach_turn(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """
    One question to the coach and its answer. Shared by typed messages and
    by buttons that ask the coach something on the user's behalf (the
    workout builder), so both get the same quota, errors and follow-ups.
    """
    chat_id = update.effective_chat.id

    def _run() -> tuple[str, set[str]]:
        # A fresh session inside the worker thread: SQLModel/SQLAlchemy
        # sessions are not safe to share across threads.
        with Session(engine) as session:
            user = _find_user(session, chat_id)
            if user is None:
                raise LookupError(f"no user for chat_id {chat_id}")
            user_id = user.id
        # The same path the website uses: one turn per user across every
        # process, the quota counted across channels, one shared history.
        return coach_turn.run_coach_turn(user_id, text, channel=CHANNEL_TELEGRAM)

    # Typing runs for as long as the answer takes. A single send_action
    # only holds the indicator for about five seconds, and a tool-using
    # answer regularly takes far longer - so one call left the user
    # staring at silence, which is exactly what "is this thing broken?"
    # feels like.
    typing = asyncio.create_task(_keep_typing(update.effective_chat))
    try:
        started = clock.now_utc()
        reply, tools_used = await asyncio.get_running_loop().run_in_executor(coach_executor, _run)
    except coach_turn.CoachBusy:
        # Only when the same person asked from the website a moment ago and
        # that answer is still being written - Telegram's own messages are
        # already queued one by one before they get here.
        await update.effective_chat.send_message(
            "⏳ אני עוד עונה על השאלה הקודמת שלך (מהאתר). נסה שוב בעוד רגע.",
            reply_markup=MAIN_KEYBOARD,
        )
        return
    except QuotaExceeded as exc:
        # Not an error: the ceiling did its job. Leave chat mode on so the
        # user can keep the thread when the window resets, and keep the menu
        # attached - the free buttons genuinely still work, and saying so
        # turns a refusal into a redirect.
        logger.info("Quota reached for chat_id %s", chat_id)
        await update.effective_chat.send_message(
            exc.message,
            reply_markup=MAIN_KEYBOARD,
        )
        return
    except ClaudeNotConfiguredError:
        context.user_data[CHAT_MODE_KEY] = False
        await update.effective_chat.send_message(
            "🤖 *המאמן לא מחובר*\n\nחסר מפתח API. שאר הכפתורים עובדים כרגיל.",
            parse_mode="Markdown",
            reply_markup=MAIN_KEYBOARD,
        )
        return
    except ClaudeOutOfCreditError:
        logger.error("Anthropic credit exhausted (chat_id %s)", chat_id)
        await update.effective_chat.send_message(
            "💳 *נגמר האשראי במנוי ה-AI*\n\n"
            "אני לא יכול לענות עד שתיטען יתרה בחשבון Anthropic.\n"
            "בינתיים כל שאר הכפתורים עובדים - הנתונים שלך זמינים כרגיל.",
            parse_mode="Markdown",
            reply_markup=MAIN_KEYBOARD,
        )
        return
    except ClaudeAuthError:
        logger.error("Anthropic key rejected (chat_id %s)", chat_id)
        await update.effective_chat.send_message(
            "🔑 *מפתח ה-AI נדחה*\n\n"
            "ייתכן שהמפתח בוטל או הוחלף. צריך לעדכן אותו בהגדרות המערכת.\n"
            "שאר הכפתורים עובדים כרגיל.",
            parse_mode="Markdown",
            reply_markup=MAIN_KEYBOARD,
        )
        return
    except ClaudeUnavailableError:
        logger.warning("Anthropic temporarily unavailable (chat_id %s)", chat_id)
        await update.effective_chat.send_message(
            "📡 *שירות ה-AI לא זמין כרגע*\n\nזו תקלה זמנית - נסה שוב בעוד דקה.",
            parse_mode="Markdown",
        )
        return
    except Exception:
        logger.exception("Coach chat failed for chat_id %s", chat_id)
        await update.effective_chat.send_message("משהו השתבש אצלי 😕 נסה שוב בעוד רגע.")
        return
    finally:
        # Always stop the indicator, including on every error path above -
        # otherwise it keeps typing forever after a failure.
        typing.cancel()

    # Keep the exit button on screen so the way out stays visible for as
    # long as the conversation runs.
    # The menu stays up unless the member chose chat mode to hide it.
    keyboard = CHAT_KEYBOARD if context.user_data.get(CHAT_MODE_KEY) else MAIN_KEYBOARD
    await _reply(update, reply, reply_markup=keyboard)

    # A plan the coach just drafted is a proposal, not the user's plan. The
    # approve button is what moves it into tracking - keyed off the tool
    # actually having run rather than off anything in the reply text, which
    # the model is free to word however it likes.
    if "build_workout" in tools_used:
        await show_new_workouts(update, chat_id, since=started)

    if "propose_training_program" in tools_used:
        await show_program_proposal(update, chat_id)

    if "build_week" in tools_used:
        await show_week_proposal(update, chat_id, since=started)

    if "set_training_plan" in tools_used:
        await update.effective_chat.send_message(
            "התוכנית הזו עדיין *לא* נכנסה למעקב.\n"
            "אפשר לבקש שינויים, או לאשר אותה 👇",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ אישור התוכנית", callback_data="plan:approve"),
                        InlineKeyboardButton("🗑 לא, תודה", callback_data="plan:discard"),
                    ]
                ]
            ),
        )


async def on_talk_about_it(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    The "💬 לדבר על זה" button under every unprompted coach message. Same as
    entering chat mode from the menu - the message itself is already in the
    chat history, so the coach knows what "this" refers to.
    """
    query = update.callback_query
    await query.answer()

    if await _require_active(update) is None:
        return

    if not settings.is_claude_configured:
        await query.message.reply_text("🤖 המאמן החכם לא מחובר כרגע. שאר הכפתורים עובדים כרגיל.")
        return

    context.user_data[CHAT_MODE_KEY] = True
    await query.message.reply_text(
        "💬 *מצב שיחה*\n\n"
        "שאל אותי כל דבר על ההודעה הזו - היא כבר אצלי.\n\n"
        "לחזרה לתפריט - לחץ ⬅️ חזרה לתפריט",
        parse_mode="Markdown",
        reply_markup=CHAT_KEYBOARD,
    )
