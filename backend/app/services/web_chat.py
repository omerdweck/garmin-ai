"""
The coach chat on the website: what the chat screen shows, and the
proposal cards that can be accepted from either channel.

Two halves, run by two different processes:

  - Reading (history, pending cards) runs in the website process, as web_rw,
    which may read the conversation and the proposals but write neither.
  - Acting (a question to the coach, approving a plan, sending a workout to
    the watch) runs in the worker. The website only queues it: the worker
    holds the Anthropic key and the Garmin tokens, the website holds neither.

The cards are not tied to the turn that produced them. A card is a proposal
still waiting in the database - so a plan the coach drafted in Telegram shows
on the website too, and one approved in Telegram is simply gone from here.
"""

import logging
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from sqlmodel import Session, col, select

from app.core import clock
from app.core.claude_client import (
    ClaudeAuthError,
    ClaudeNotConfiguredError,
    ClaudeOutOfCreditError,
    ClaudeUnavailableError,
)
from app.core.garmin_client import GarminAuthError, GarminRateLimitError, GarminRequestError
from app.models.chat_message import ChatMessage
from app.models.user import User
from app.models.workout import STATUS_DRAFT, STATUS_SENT, StoredWorkout
from app.services import plan_view, program_review, program_view, training_program
from app.services import workouts as workout_service
from app.services.coach_turn import CoachBusy
from app.services.usage_limits import QuotaExceeded
from app.services.web_planner import workout_files
from app.services.workout_schema import estimated_seconds, parse_workout
from app.services.workout_view import SPORT_LABELS, describe

logger = logging.getLogger(__name__)

HISTORY_PAGE = 50
# A single workout the coach built and nobody decided about: offered for this
# long, then it stops cluttering the chat (it is still in the bot's lists).
DRAFT_WORKOUT_DAYS = 14
# Days a workout can be put on, counted from today - the same week ahead the
# bot's day picker offers.
PICKABLE_DAYS = 8

MAX_QUESTION_CHARS = 2000


# --- reading ---------------------------------------------------------------------


def history(
    session: Session,
    user_id: int,
    before_id: Optional[int] = None,
    limit: int = HISTORY_PAGE,
    after_id: Optional[int] = None,
) -> dict:
    """
    The newest `limit` messages (older than `before_id`), oldest first, and
    whether more exist. With `after_id`: only what came after it - how the
    page picks up lines written meanwhile in Telegram. Ids only grow, so a
    line is never shown twice or skipped.
    """
    query = select(ChatMessage).where(ChatMessage.user_id == user_id)
    if after_id is not None:
        rows = session.exec(
            query.where(ChatMessage.id > after_id).order_by(col(ChatMessage.id)).limit(limit + 1)
        ).all()
        more = len(rows) > limit
        rows = rows[:limit]
    else:
        if before_id is not None:
            query = query.where(ChatMessage.id < before_id)
        rows = session.exec(query.order_by(col(ChatMessage.id).desc()).limit(limit + 1)).all()
        more = len(rows) > limit
        rows = list(reversed(rows[:limit]))
    return {
        "messages": [
            {
                "id": r.id,
                "role": r.role,
                "content": r.content,
                "channel": r.channel,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
        "more": more,
    }


def _minutes(workout) -> int:
    return round(estimated_seconds(workout) / 60)


def day_choices(today: date, count: int = 0) -> list[dict]:
    return [
        {"date": d.isoformat(), "label": plan_view.day_label(d, today)}
        for d in (today + timedelta(days=i) for i in range(count or PICKABLE_DAYS))
    ]


_day_choices = day_choices


def _workout_card_fields(user, row: StoredWorkout, ftp: Optional[int] = None) -> Optional[dict]:
    workout, _ = parse_workout(row.spec)
    if workout is None:
        return None  # stored before a rule tightened: the bot will not send it either
    emoji, label = SPORT_LABELS.get(row.sport, ("🏅", row.sport))
    return {
        "id": row.id,
        "name": row.name,
        "sport": label,
        "emoji": emoji,
        "minutes": _minutes(workout),
        "day": row.scheduled_for.isoformat() if row.scheduled_for else None,
        "text": describe(workout),
        "can_send": workout_service.can_send_to_watch(user, row.sport),
        "files": workout_files(user, row, ftp),
    }


def _utc_iso(moment: datetime) -> str:
    """
    A card's time in the same shape as a chat message's created_at (UTC, no
    zone), so the page can place the card among the messages by comparing
    the two directly.
    """
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment.isoformat()


def pending_cards(session: Session, user_id: int) -> list[dict]:
    """
    Everything the coach proposed that still waits for the member's answer:
    training plans, single workouts, and proposed weeks.

    Each card carries created_at - when the coach proposed it - so the page
    shows it at that point in the conversation, not after all of it.
    """
    # Only the columns the website's role may read: the user row also holds
    # the password hash and flags this process has no business loading.
    found = session.exec(select(User.id, User.telegram_chat_id).where(User.id == user_id)).first()
    if found is None:
        return []
    user = SimpleNamespace(id=found.id, telegram_chat_id=found.telegram_chat_id)
    ftp = workout_service.user_ftp(session, user_id)
    today = clock.today()
    cards: list[dict] = []

    plans = plan_view.pending_plans(session, user_id)
    if plans:
        cards.append(
            {
                "kind": "plan",
                "key": "plan:" + ",".join(str(p.id) for p in plans),
                "title": "תוכנית אימונים שממתינה לאישור",
                "text": "\n\n".join(plan_view.format_plan(session, p) for p in plans),
                "created_at": _utc_iso(min(p.created_at for p in plans)),
            }
        )

    program = training_program.proposed(session, user_id)
    if program is not None:
        cards.append(
            {
                "kind": "plan",
                "key": f"program:{program.id}",
                "title": "תוכנית לפי מטרה שממתינה לאישור",
                "text": program_view.describe(program),
                "created_at": _utc_iso(program.created_at),
                "proposal_id": str(program.id),
                "buttons": [
                    {"action": "program_approve", "label": "אישור"},
                    {"action": "program_discard", "label": "ביטול"},
                ],
            }
        )

    review = program_review.waiting(session, user_id)
    if review is not None:
        cards.append(
            {
                "kind": "plan",
                "key": f"review:{review.id}",
                "title": "הצעה לשבוע הקרוב",
                "text": review.text,
                "created_at": _utc_iso(review.created_at),
                "proposal_id": str(review.id),
                "buttons": [
                    {"action": "review_accept", "label": "אישור"},
                    {"action": "review_keep", "label": "להשאיר כמו שהיה"},
                ],
            }
        )

    since = clock.now_utc() - timedelta(days=DRAFT_WORKOUT_DAYS)
    drafts = session.exec(
        select(StoredWorkout)
        .where(
            StoredWorkout.user_id == user_id,
            StoredWorkout.status == STATUS_DRAFT,
            StoredWorkout.proposal_id.is_(None),
            StoredWorkout.created_at >= since.replace(tzinfo=None),
        )
        .order_by(col(StoredWorkout.id))
    ).all()
    for row in drafts:
        fields = _workout_card_fields(user, row, ftp)
        if fields is not None:
            cards.append(
                {
                    "kind": "workout",
                    "key": f"workout:{row.id}",
                    "days": _day_choices(today),
                    "created_at": _utc_iso(row.created_at),
                    **fields,
                }
            )

    proposal_ids: list[str] = []
    for pid in session.exec(
        select(StoredWorkout.proposal_id)
        .where(
            StoredWorkout.user_id == user_id,
            StoredWorkout.status == STATUS_DRAFT,
            StoredWorkout.proposal_id.is_not(None),
        )
        .order_by(col(StoredWorkout.id))
    ).all():
        if pid not in proposal_ids:
            proposal_ids.append(pid)
    for pid in proposal_ids:
        rows = workout_service.proposal_rows(session, user_id, pid)
        items = []
        for row in rows:
            fields = _workout_card_fields(user, row, ftp)
            if fields is not None:
                items.append({**fields, "status": row.status})
        if any(item["status"] == STATUS_DRAFT for item in items):
            cards.append(
                {
                    "kind": "week",
                    "key": f"week:{pid}",
                    "proposal_id": pid,
                    "title": f"הצעה לשבוע · {len(items)} אימונים",
                    "workouts": items,
                    "created_at": _utc_iso(min(row.created_at for row in rows)),
                }
            )
    return cards


# --- acting (in the worker) ---------------------------------------------------------

CARD_ACTIONS = {
    "plan_approve", "plan_discard",
    "workout_save", "workout_send", "workout_discard",
    "week_all", "week_keep", "week_drop",
    "program_approve", "program_discard", "review_accept", "review_keep",
}
# Between two workouts sent to Garmin in a row: one account, one address,
# spread out like the scheduled sync and the bot's own "send the whole week".
SEND_SPACING_SECONDS = 3


class CardError(Exception):
    """A card action that cannot be done; the message is shown to the member as is."""


def _day(day_iso: Optional[str]) -> date:
    try:
        day = date.fromisoformat(day_iso or "")
    except ValueError:
        raise CardError("צריך לבחור יום.")
    today = clock.today()
    if not today <= day < today + timedelta(days=PICKABLE_DAYS + 7):
        raise CardError("אפשר לבחור יום מהיום ועד השבועיים הקרובים.")
    return day


def _own_draft(session: Session, user_id: int, workout_id: Optional[int]) -> StoredWorkout:
    row = session.get(StoredWorkout, workout_id or 0)
    if row is None or row.user_id != user_id:
        raise CardError("האימון הזה כבר לא קיים.")
    if row.status != STATUS_DRAFT:
        # Decided already - in Telegram, in another tab, or a moment ago.
        raise CardError("כבר החלטת על האימון הזה.")
    return row


def _send_week(session: Session, user: User, rows: list[StoredWorkout], to_watch: bool, tasks) -> str:
    saved = sent = 0
    stopped: Optional[str] = None
    for row in rows:
        workout_service.plan_workout(session, user.id, row.id, row.scheduled_for, via="web")
        workout_service.retire_old_version_of(session, user.id, row, tasks, tell=False)
        saved += 1
        if not to_watch or stopped or not workout_service.can_send_to_watch(user, row.sport):
            continue
        if sent:
            time.sleep(SEND_SPACING_SECONDS)
        try:
            workout_service.send_to_watch(session, user, row.id, row.scheduled_for, via="web")
            sent += 1
        except GarminRateLimitError:
            stopped = "גרמין הגבילו את הבקשות, אז השאר נשמרו בלי לעבור לשעון."
        except GarminAuthError:
            stopped = "החיבור לגרמין פג תוקף, אז השאר נשמרו בלי לעבור לשעון."
        except (GarminRequestError, workout_service.WorkoutNotFound):
            logger.exception("Garmin rejected workout %s from the website", row.id)
    lines = [f"💾 {saved} אימונים נשמרו בלו״ז."]
    if to_watch:
        lines.append(f"📲 {sent} עברו ללוח של Garmin, ויופיעו בשעון אחרי הסנכרון הבא.")
    if stopped:
        lines.append(stopped)
    return "\n".join(lines)


def act_on_card(
    session: Session,
    user_id: int,
    action: str,
    workout_id: Optional[int] = None,
    day_iso: Optional[str] = None,
    proposal_id: Optional[str] = None,
) -> str:
    """
    Runs one card button. Returns what to tell the member; raises CardError
    with the reason when it can't be done. Garmin calls happen here, so this
    runs in the worker.
    """
    from app import tasks  # the worker's own task registry, for the old version's removal

    user = session.get(User, user_id)
    if user is None or not user.is_active:
        raise CardError("החשבון לא פעיל.")

    if action == "plan_approve":
        if plan_view.approve_plans(session, user_id) == 0:
            raise CardError("אין תוכנית שממתינה לאישור - אולי כבר אישרת אותה בטלגרם.")
        return "✅ התוכנית נכנסה למעקב."

    if action == "plan_discard":
        if plan_view.discard_pending(session, user_id) == 0:
            raise CardError("אין תוכנית שממתינה לאישור.")
        return "🗑 ההצעה נמחקה. התוכנית הקודמת שלך נשארה כמו שהיא."

    if action in ("review_accept", "review_keep"):
        review_id = int(proposal_id) if (proposal_id or "").isdigit() else 0
        if action == "review_keep":
            if not program_review.keep(session, user_id, review_id):
                raise CardError(program_view.CLOSED_TEXT)
            return program_view.KEPT_TEXT
        left = program_review.accept(session, user_id, review_id)
        if left is None:
            raise CardError(program_view.CLOSED_TEXT)
        return program_view.accepted_text(left)

    if action in ("program_approve", "program_discard"):
        program_id = int(proposal_id) if (proposal_id or "").isdigit() else 0
        if action == "program_discard":
            if not training_program.reject(session, user_id, program_id):
                raise CardError("ההצעה הזו כבר טופלה - אולי בטלגרם.")
            return "🗑 ההצעה בוטלה. אפשר לכתוב למאמן מה לשנות."
        if training_program.approve(session, user_id, program_id) is None:
            raise CardError("ההצעה הזו כבר טופלה - אולי בטלגרם.")
        return "✅ יוצאים לדרך. השבוע הראשון כבר בלו״ז."

    if action in ("week_all", "week_keep", "week_drop"):
        rows = [
            r for r in workout_service.proposal_rows(session, user_id, proposal_id or "")
            if r.status == STATUS_DRAFT
        ]
        if not rows:
            raise CardError("ההצעה הזו כבר טופלה - אולי בטלגרם.")
        if action == "week_drop":
            for r in rows:
                workout_service.discard_draft(session, user_id, r.id, via="web")
            return "🗑 ההצעה בוטלה. אפשר לבקש מהמאמן שבוע אחר."
        return _send_week(session, user, rows, to_watch=action == "week_all", tasks=tasks)

    row = _own_draft(session, user_id, workout_id)

    if action == "workout_discard":
        workout_service.discard_draft(session, user_id, row.id, via="web")
        return "🗑 האימון נמחק."

    day = _day(day_iso) if day_iso or not row.scheduled_for else row.scheduled_for

    if action == "workout_save":
        workout_service.plan_workout(session, user_id, row.id, day, via="web")
        workout_service.retire_old_version_of(session, user_id, row, tasks, tell=False)
        return f"💾 נשמר ל{plan_view.day_label(day)}."

    if action == "workout_send":
        if not workout_service.can_send_to_watch(user, row.sport):
            raise CardError("שליחה לשעון לענף הזה עוד לא פתוחה.")
        # Saved for that day first: if Garmin refuses, it is still in the week.
        workout_service.plan_workout(session, user_id, row.id, day, via="web")
        workout_service.retire_old_version_of(session, user_id, row, tasks, tell=False)
        try:
            sent = workout_service.send_to_watch(session, user, row.id, day, via="web")
        except GarminRateLimitError:
            raise CardError("⏳ גרמין מגבילים כרגע את הבקשות. האימון נשמר ליום הזה - אפשר לשלוח אותו לשעון בעוד כמה דקות.")
        except GarminAuthError:
            raise CardError("🔌 החיבור לגרמין פג תוקף. האימון נשמר ליום הזה, ואפשר לשלוח אותו אחרי שתתחבר מחדש.")
        except GarminRequestError:
            logger.exception("Garmin rejected workout %s from the website", row.id)
            raise CardError("⚠️ Garmin לא קיבלו את האימון. הוא נשמר ליום הזה. אפשר לבקש מהמאמן גרסה פשוטה יותר.")
        except workout_service.WorkoutNotFound:
            raise CardError("האימון הזה לא זמין לשליחה.")
        assert sent.status == STATUS_SENT
        return f"📲 {sent.name} נכנס ללוח של Garmin ל{plan_view.day_label(day)}. הוא יופיע בשעון אחרי הסנכרון הבא."

    raise CardError("פעולה לא מוכרת.")


def error_message(exc: BaseException) -> str:
    """What the chat shows when a question could not be answered."""
    if isinstance(exc, CoachBusy):
        return "⏳ אני עוד עונה על השאלה הקודמת שלך (אולי מטלגרם). נסה שוב בעוד רגע."
    if isinstance(exc, QuotaExceeded):
        return exc.message
    if isinstance(exc, ClaudeNotConfiguredError):
        return "🤖 המאמן לא מחובר כרגע. שאר האתר עובד כרגיל."
    if isinstance(exc, ClaudeOutOfCreditError):
        return "💳 המאמן לא זמין כרגע. שאר האתר עובד כרגיל - הנתונים שלך זמינים."
    if isinstance(exc, ClaudeAuthError):
        return "🔑 המאמן לא זמין כרגע בגלל תקלה בהגדרות. שאר האתר עובד כרגיל."
    if isinstance(exc, ClaudeUnavailableError):
        return "📡 שירות ה־AI לא זמין כרגע. זו תקלה זמנית - נסה שוב בעוד דקה."
    return "משהו השתבש אצלי 😕 נסה שוב בעוד רגע."
