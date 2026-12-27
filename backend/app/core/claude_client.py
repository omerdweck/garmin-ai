"""
The AI coach: wraps the Claude Messages API with tool use, so Claude can
pull the user's real Garmin data instead of being handed a dump of it.

Why tools rather than stuffing data into the prompt: the alternative is
sending every metric and activity on every message, which costs tokens on
every "thanks!" and grows without bound as history accumulates. With
tools, Claude asks for exactly the slice each question needs.

The tool loop here is manual (rather than the SDK's beta tool_runner)
because each tool call needs the caller's DB session and user_id, and
because the loop is short and worth being able to read end to end.

Every tool is scoped to one user_id, bound from the caller - the model
never supplies or influences which user's data is read. That's what makes
this safe to run for many users on one bot.
"""

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import anthropic
import httpx2  # the HTTP library inside the Anthropic SDK
from sqlmodel import Session, col, delete, select

from app.core import clock
from app.core.claude_pricing import calculate_cost
from app.services.calorie_tracking import (
    burned_on,
    consumed_on,
    is_burn_provisional,
)
from app.core.claude_prompts import (
    ANOMALY_SYSTEM_PROMPT,
    COACH_SYSTEM_PROMPT,
    POST_WORKOUT_SYSTEM_PROMPT,
    DAILY_SUMMARY_SYSTEM_PROMPT,
    WEEKLY_SUMMARY_SYSTEM_PROMPT,
)
from app.core.config import settings
from app.models.activity import SOURCE_MANUAL, Activity
from app.services.activity_numbers import mm_ss, pace_seconds, timer_seconds, watch_time
from app.models.chat_message import CHANNEL_TELEGRAM, ChatMessage
from app.models.daily_metric import DailyMetric
from app.models.meal_plan import MEAL_SLOTS, MealOption, MealPlan
from app.models.personal_record import PersonalRecord
from app.models.plan_session import DAY_KEYS, DAY_NAMES_HE, PlanSession, week_index
from app.models.training_plan import TrainingPlan
from app.models.usage_event import UsageEvent
from app.services.anomalies import health_overview
from app.services import readiness
from app.services.workout_schema import parse_workout, search_exercises, tool_input_schema
from app.services.workout_view import describe as describe_workout
from app.core.program_tools import PROGRAM_PROMPT, PROGRAM_TOOLS
from app.services import coach_memory, training_history, training_program, workout_log
from app.services.schedule import schedule_as_dict
from app.services.workouts import can_send_to_watch, save_week, save_workout, scheduled_between, user_ftp
from app.services import gender, goal_race
from app.services.athlete_profile import add_note, profile_as_dict, profile_prompt_block, update_profile
from app.services.records import format_value, record_meta
from app.services.weekly_report import build_weekly_facts, format_weekly_facts
from app.models.user import User

logger = logging.getLogger(__name__)

# How many past chat turns to replay as context. Enough to hold a thread
# ("what about last week?"), small enough that cost stays flat over time.
CHAT_HISTORY_LIMIT = 20

# Safety valve on the tool loop. A question uses 1-2 rounds; building a
# week (read data, look up exercises, build, revise) can need several more.
# Six was too few for that, and the turn ended with no answer at all.
MAX_TOOL_ROUNDS = 10

# Output ceiling per call. A whole week of structured workouts is a large
# tool input, and 2,000 tokens cut it off mid-way. Only tokens actually
# written are paid for, so a high ceiling costs nothing on short answers.
CHAT_MAX_TOKENS = 8000

# Asked for when a turn would otherwise end without a word to the athlete.
WRAP_UP_REQUEST = "(כתוב עכשיו למתאמן תשובה קצרה: מה עשית ומה הצעד הבא. בלי כלים.)"


class ClaudeNotConfiguredError(RuntimeError):
    """Raised when the coach is used before ANTHROPIC_API_KEY is set."""


class ClaudeOutOfCreditError(RuntimeError):
    """Raised when the Anthropic account has no credit left."""


class ClaudeAuthError(RuntimeError):
    """Raised when the API key is rejected - wrong, revoked or expired."""


class ClaudeUnavailableError(RuntimeError):
    """Raised for transient problems: network, rate limits, Anthropic outages."""


# A ceiling on one API call. The SDK's own default is ten minutes, which is
# ten minutes of a coach thread held by a request that is not coming back. A
# real answer arrives far inside this.
CLAUDE_TIMEOUT_SECONDS = 120.0

# A whole chat turn. The website's turns run on threads, where Celery's own
# time limits do nothing, so the turn watches the clock itself: no new round of
# tools after the first number, and each call gets what is left of the second
# (but never less than the last, enough for a short closing answer).
TURN_ROUNDS_SECONDS = 180.0
TURN_SECONDS = 240.0
LAST_CALL_SECONDS = 30.0

_shared_client: Optional[anthropic.Anthropic] = None
_shared_client_lock = threading.Lock()


def _client() -> anthropic.Anthropic:
    """
    One client for the whole process, created on first use.

    A new client per call opened a new HTTPS connection - TLS handshake and
    all - for every call, including each extra round of a tool-using turn.
    The shared one keeps connections open and reuses them. The SDK client is
    safe to share between threads, which matters because the coach runs on
    several at once.
    """
    global _shared_client
    if not settings.is_claude_configured:
        raise ClaudeNotConfiguredError("ANTHROPIC_API_KEY is not set")
    if _shared_client is None:
        with _shared_client_lock:
            if _shared_client is None:  # another thread may have won the race
                _shared_client = anthropic.Anthropic(
                    api_key=settings.anthropic_api_key,
                    timeout=CLAUDE_TIMEOUT_SECONDS,
                )
    return _shared_client


def _record_usage(session: Session, user_id: int, kind: str, model: str, usage) -> None:
    """
    Persist what one API call consumed.

    Wrapped so it can never break a conversation: an accounting failure must
    not cost the user their reply. The consequence of a swallowed error here
    is an under-reported cost, which the warning in the log makes visible.

    The cache counters are read defensively - they are absent on responses
    that used no caching, and getattr keeps this working if the SDK renames
    or drops them.
    """
    try:
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        event = UsageEvent(
            user_id=user_id,
            kind=kind,
            model=model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cost_usd=calculate_cost(
                model,
                usage.input_tokens,
                usage.output_tokens,
                cache_read,
                cache_write,
            ),
        )
        session.add(event)
        session.commit()
    except Exception:
        logger.exception("Failed to record usage for user %s", user_id)
        session.rollback()


# The short, templated messages - one per user per day or per workout, written
# to explicit rules. They go to the light model; everything that needs
# judgement (the conversation with its tools, the weekly reading) stays on
# the main one.
LIGHT_KINDS = {"daily_summary", "post_workout", "anomaly"}

# Room for the model's own thinking as well as the message: on the 5.5
# models thinking is on by default and counts toward max_tokens, so the old
# ceilings sized for text alone (400-600) could cut a message off mid-way.
# Unused room costs nothing.
LIGHT_MAX_TOKENS = 2000
# The weekly paragraph, on the main model at medium effort - same reasoning.
WEEKLY_MAX_TOKENS = 2000


def model_for(kind: str) -> str:
    return settings.claude_model_light if kind in LIGHT_KINDS else settings.claude_model


def _call_claude(
    client: anthropic.Anthropic,
    *,
    session: Optional[Session] = None,
    user_id: Optional[int] = None,
    kind: str = "chat",
    on_text: Optional[Callable[[str], None]] = None,
    **kwargs,
):
    """
    Single place where the API is actually called, so every failure mode
    gets classified once instead of surfacing to the user as one generic
    "something went wrong".

    The distinction matters because the fixes are completely different:
    out of credit is something the *owner* has to top up, a bad key is a
    deployment problem, and a network blip just needs retrying. Telling
    the user which one it is saves them guessing.

    Being the one choke point, this is also where usage is metered - every
    call is counted exactly once, including the extra rounds of a tool-use
    loop, which a caller-side counter would have missed.

    `on_text` gets the answer's text so far, again and again, as it is written.
    """
    if session is not None:
        # Gives the database connection back for the 10-30 seconds of waiting.
        # Held, it made the size of the connection pool the number of people
        # the coach could answer at once. The session takes one again by
        # itself at its next query.
        session.commit()
    try:
        response = _streamed(client, on_text, kwargs) if on_text else client.messages.create(**kwargs)
        if session is not None and user_id is not None:
            _record_usage(session, user_id, kind, kwargs.get("model", "unknown"), response.usage)
        return response
    except anthropic.AuthenticationError as exc:
        raise ClaudeAuthError(str(exc)) from exc
    except anthropic.PermissionDeniedError as exc:
        raise ClaudeAuthError(str(exc)) from exc
    except anthropic.BadRequestError as exc:
        # Credit exhaustion arrives as a 400, not a dedicated exception
        # type - the message is the only thing distinguishing it from a
        # genuinely malformed request.
        if "credit balance" in str(exc).lower():
            raise ClaudeOutOfCreditError(str(exc)) from exc
        raise
    except anthropic.RateLimitError as exc:
        raise ClaudeUnavailableError(str(exc)) from exc
    except anthropic.APIConnectionError as exc:
        raise ClaudeUnavailableError(str(exc)) from exc
    except anthropic.APIStatusError as exc:
        if exc.status_code >= 500:
            raise ClaudeUnavailableError(str(exc)) from exc
        raise


def _streamed(client: anthropic.Anthropic, on_text: Callable[[str], None], kwargs: dict):
    """
    The same call and the same final message, with the text handed over as it
    arrives. The SDK retries a request that fails before it starts; one that
    breaks in the middle is asked again here, once, without streaming.
    """
    deadline = time.monotonic() + kwargs.get("timeout", CLAUDE_TIMEOUT_SECONDS)
    try:
        with client.messages.stream(**kwargs) as stream:
            written = ""
            for piece in stream.text_stream:
                written += piece
                on_text(written)
                # The request's timeout is for each read; a slow trickle would never reach it.
                if time.monotonic() > deadline:
                    raise ClaudeUnavailableError("the answer took too long")
            return stream.get_final_message()
    except (httpx2.HTTPError, anthropic.APIStatusError) as exc:
        # A refusal before the first word has its own status, and was already
        # retried if it was worth it; "overloaded" in mid-answer comes as a 200.
        if isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 400:
            raise
        logger.warning("Claude's stream broke; asking again without it", exc_info=True)
        on_text("")
        return client.messages.create(**{**kwargs, "timeout": max(LAST_CALL_SECONDS, deadline - time.monotonic())})


# --------------------------------------------------------------------------
# Tool definitions (the schemas Claude sees) and their implementations
# --------------------------------------------------------------------------

def _with_replaces(schema: dict) -> dict:
    """build_workout's input: the workout, plus which existing workout it is a new version of."""
    schema = json.loads(json.dumps(schema))
    schema["properties"]["replaces_workout_id"] = {
        "type": "integer",
        "description": (
            "Only when the athlete asked to change an existing workout: its workout_id. The old one "
            "is removed (from the watch too) once they keep the new version."
        ),
    }
    schema["properties"]["change_reason"] = {
        "type": "string",
        "description": "With replaces_workout_id: why the athlete wanted the change, in their own words. Omit if they didn't say.",
    }
    return schema


# set_training_plan (an undated weekly template) is retired from the coach's
# tools: weeks are now built dated, with build_week. Its executor below stays
# while templates saved before it exist; remove both together.
TOOLS = [
    {
        "name": "get_recent_daily_metrics",
        "description": (
            "Fetches the user's daily health metrics from their Garmin watch: sleep duration and "
            "stages, resting/min/max heart rate, HRV, VO2 max, stress, Body Battery, steps, "
            "calories and intensity minutes. Returns one entry per day, most recent first. "
            "Days the watch wasn't worn are missing or have null fields. Use this for any question "
            "about how the user is feeling, recovering, sleeping, or trending.\n\n"
            "Also includes Garmin's own training-load figures, which are the best answer to 'am I "
            "doing too much / too little': training_load_acute_7d against training_load_chronic_28d "
            "(acute well below chronic means detraining, well above means a hard block), plus "
            "training_status, load_balance, readiness_score (0-100), readiness_level and "
            "recovery_time_minutes. Always prefer these over counting workouts yourself - they come "
            "from sensor data and are calibrated to this individual.\n\n"
            "Also includes Garmin's predicted race finish times in seconds "
            "(race_predict_5k_seconds, _10k_, _half_, _marathon_). These are the most direct answer "
            "to 'am I on track for my goal' - compare the prediction against a stated target time. "
            "They are estimates from current fitness, never measured results, and must be described "
            "as such. Their movement over weeks is a real progress signal: a 10K prediction drifting "
            "a minute slower means fitness fell, not that one day went badly."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "How many days back to fetch (1-60). Use 7 for 'this week', 14 for trends, 1-2 for 'today'.",
                }
            },
            "required": ["days"],
        },
    },
    {
        "name": "get_recent_activities",
        "description": (
            "Fetches the user's recorded workouts (runs, rides, swims, strength sessions) with "
            "type, start time, duration, distance, average/max heart rate and calories. Most "
            "recent first. Use this for any question about training, workouts, pace, or volume."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "How many recent workouts to fetch (1-30).",
                }
            },
            "required": ["limit"],
        },
    },
    {
        "name": "get_training_goal",
        "description": (
            "Returns the training goal the user previously told the coach, or null if none is set, and "
            "the goal race they entered in the app (name, date, distance, target time), if any. "
            "Check this before proposing a training plan so advice matches what they're working toward."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "set_training_goal",
        "description": (
            "Saves or updates the user's training goal so it persists across conversations. Call "
            "this whenever the user states what they're training for (a race, a distance, a pace, "
            "a date, losing weight, general fitness)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "goal": {
                    "type": "string",
                    "description": "The goal in the user's own words, e.g. 'לרוץ 10 ק\"מ מתחת ל-50 דקות עד נובמבר'.",
                }
            },
            "required": ["goal"],
        },
    },
    {
        "name": "get_training_plans",
        "description": (
            "Returns the OLD-style weekly templates (undated, one per discipline) prescribed "
            "before dated schedules existed, each with the date it was written. For what is "
            "planned on actual days use get_training_schedule. Call this before answering anything about progress, "
            "adherence, or 'the plan you gave me' - the chat history only holds the last few turns, "
            "so an older plan is not in context. Never describe a plan from memory: if this returns "
            "nothing for a discipline, say so instead of inventing one."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "delete_training_plan",
        "description": (
            "Removes the plan for one discipline - use when the user says they are stopping that "
            "training, or the event it was built for has passed, or when a dated week from "
            "build_week takes its place and they want the old template gone."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "discipline": {
                    "type": "string",
                    "enum": ["running", "swimming", "cycling", "strength", "general"],
                }
            },
            "required": ["discipline"],
        },
    },
    {
        "name": "get_personal_records",
        "description": (
            "Returns the user's personal records from Garmin, per sport. Call this when they ask "
            "about their bests, when setting a goal or a plan that involves a target time or "
            "distance, or when judging whether a result was strong for them - a 24-minute 5 km "
            "means one thing for someone whose record is 21:50 and another for someone at 30:00.\n\n"
            "Each record has `value_text` already formatted for display, plus `value` with its "
            "`unit` ('time' in seconds, 'distance' in metres) and `lower_is_better` so you can "
            "compare correctly - a faster time is a SMALLER number, a longer distance a BIGGER "
            "one. `achieved_at` is when it was set; a record from years ago is context worth "
            "using, not a current fitness level.\n\n"
            "Two things not to get wrong. These are Garmin's records, which include the best "
            "segment INSIDE a longer workout - a 5 km record may come from within a 10 km run, so "
            "never describe it as a race the user ran. And the list covers only the record types "
            "Garmin labels reliably: a sport or distance missing from it means we have no record "
            "for it, NOT that the user has never done it. Never invent a record that is not here."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_calorie_status",
        "description": (
            "Returns the user's calorie tracking state: whether it is on at all, their daily "
            "target, and the last few days of intake against what Garmin measured they burned. "
            "`tracking: false` means the user has not opted in - say nothing about calories in "
            "that case and do not push them to start unless they raise it.\n\n"
            "For each day: `consumed` is what the user logged by hand, `burned` is Garmin's TOTAL "
            "daily expenditure (BMR included, not just workouts), and `burn_source` says where it "
            "came from - 'garmin' measured, 'manual' the user typed it, 'none' means the watch was "
            "not worn. When burn_source is 'none' there is NO balance for that day; say so instead "
            "of inventing one. `burn_provisional` on today means the figure is still accumulating."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "How many days back (1-30). Use 1 for today, 7 for a week's trend.",
                }
            },
        },
    },
    {
        "name": "get_meal_plan",
        "description": (
            "Returns the user's saved meal plan: the calorie target it was built for, the "
            "reasoning behind it, and the options for each meal slot. Call this before answering "
            "anything about what they should eat or how the plan is going - chat history holds "
            "only the last few turns, so a plan from last week is not in front of you. Never "
            "describe a plan you cannot see."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "set_meal_plan",
        "description": (
            "Saves or replaces the user's meal plan. Call this whenever you build one. Give "
            "2-3 options per meal so there is real variety - a single fixed menu is one nobody "
            "follows past the third day. The options should add up to roughly the target. "
            "Saving replaces the whole plan, so send every meal every time, not just the changes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "target_calories": {
                    "type": "integer",
                    "description": "The daily intake the options add up to.",
                },
                "approach": {
                    "type": "string",
                    "description": (
                        "In Hebrew: what the plan is built around and why - protein split, meal "
                        "timing around training, anything the user asked for. Self-contained "
                        "enough to make sense weeks later without this conversation."
                    ),
                },
                "meals": {
                    "type": "array",
                    "description": "Every option, across all slots.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "slot": {
                                "type": "string",
                                "enum": ["breakfast", "lunch", "dinner", "snack"],
                            },
                            "title": {
                                "type": "string",
                                "description": "Short name in Hebrew, e.g. 'חביתה עם אבוקדו'.",
                            },
                            "description": {
                                "type": "string",
                                "description": "Portions and ingredients, in Hebrew, concrete enough to actually make.",
                            },
                            "calories": {"type": "integer"},
                        },
                        "required": ["slot", "title"],
                    },
                },
            },
            "required": ["target_calories", "approach", "meals"],
        },
    },
    {
        "name": "delete_meal_plan",
        "description": (
            "Removes the meal plan entirely. Use only when the user asks to stop - "
            "set_meal_plan already replaces an existing plan."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_athlete_profile",
        "description": (
            "Returns the athlete's long-term profile (sports, experience, which days they can "
            "train, session length, equipment, pool length, FTP, limitations) and the notes you "
            "saved earlier with `remember`. A compact copy is already in your instructions; call "
            "this when you need the note ids or want to be sure you have the latest."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_health_alerts",
        "description": (
            "Returns what is normal for this athlete (28-day mean and spread of resting HR, HRV, "
            "sleep, Body Battery and easy-run efficiency in metres per heartbeat) and any recent "
            "anomaly alerts measured against that normal - open ones and ones that ended in the "
            "last 14 days. Use it when the athlete asks about an alert, about fatigue or "
            "recovery, or before suggesting harder training. Never present an alert as a diagnosis."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_readiness_today",
        "description": (
            "Returns today's readiness snapshot, already computed: fitness, fatigue and form "
            "(42/7-day load averages; manual workouts counted by duration x perceived effort), "
            "how fast fitness rose this week, 7-day HRV and last resting HR against the athlete's "
            "own normal, sleep debt against their sleep target, and a verdict "
            "(push / normal / easy / rest) with the reasons behind it. Call it FIRST whenever the "
            "athlete asks whether to train, how hard, or how they are doing, and before "
            "prescribing any workout. Explain the numbers; do not recompute them."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "build_workout",
        "description": (
            "Builds ONE structured workout the athlete can send to their Garmin watch or download "
            "as a file. Use it whenever you prescribe a specific session (\"6x800 at 4:10\", "
            "\"45 min easy ride\", a gym session) - not for general advice. Every sport is "
            "supported: running, walking, hiking, cycling, swimming, strength, hiit, yoga, "
            "mobility, cardio. Units: pace in seconds per km with low = the FASTER end; power in "
            "watts, or power_ftp_pct in percent of FTP; time in seconds; distance in metres. "
            "Swimming needs pool_length_m (take it from the profile). Strength uses 'exercise' "
            "blocks whose names must match Garmin's catalog exactly - look them up with "
            "search_exercises first. If the workout is invalid you get a list of errors back: fix "
            "them and call again. On success the athlete sees a preview with buttons below your "
            "reply, so do not repeat every step in your text - one or two sentences on the purpose."
        ),
        "input_schema": _with_replaces(tool_input_schema()),
    },
    {
        "name": "build_week",
        "description": (
            "Builds a whole training schedule - several dated workouts - in ONE call. Use it "
            "whenever the athlete asks for a plan or schedule for the coming week(s), or for more "
            "than one workout. Every workout needs a `date` (today up to 13 days ahead) and uses "
            "the same schema as build_workout. It is a PROPOSAL: the athlete sees a day-by-day "
            "summary and reviews each workout (to the watch / keep in the bot / skip). To change "
            "anything, call build_week again with the complete updated week - it replaces the "
            "previous proposal. Check get_training_schedule first so you do not clash with what is "
            "already planned or done. If any workout is invalid, nothing is saved and you get the "
            "errors per workout to fix."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "workouts": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 14,
                    "items": tool_input_schema(),
                }
            },
            "required": ["workouts"],
        },
    },
    {
        "name": "get_training_schedule",
        "description": (
            "The athlete's training week, Sunday to Saturday: what was actually done each day "
            "(synced or added by hand), what is planned (saved in the bot or on the watch, with "
            "state planned / done / missed), and any old weekly template. week_offset 0 = this "
            "week, 1 = next week, -1 = last week. A done workout may carry against_plan: what was proposed, "
            "the verdict (met / more / partial / not_met / unknown) and each comparison, or 'extra' when it was "
            "not in the plan. A planned one may carry origin: as_proposed, changed_by_athlete, "
            "changed_with_coach, and what changed. Call it before building or changing a schedule "
            "and whenever the athlete asks what they have (or did) on a day."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"week_offset": {"type": "integer", "minimum": -4, "maximum": 2}},
        },
    },
    {
        "name": "get_waiting_proposals",
        "description": (
            "Workouts you proposed that the athlete has not approved, in full. They are not part of the plan. "
            "Call it only when the athlete refers to a proposal, for instance to correct it."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "correct_workout_match",
        "description": (
            "Records which planned workout a performed one was, when the athlete says the automatic match "
            "is wrong. activity_id is in get_training_schedule's done list; workout_id is the planned one, "
            "or null when it was an extra workout outside the plan. Only on the athlete's own word."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "activity_id": {"type": "integer"},
                "workout_id": {"type": ["integer", "null"]},
            },
            "required": ["activity_id", "workout_id"],
        },
    },
    {
        "name": "search_exercises",
        "description": (
            "Searches Garmin's strength-exercise catalog (English names, ~1,500 exercises). "
            "Returns exact names to use in build_workout, e.g. 'squat barbell' -> "
            "'Barbell Back Squat', ... Search in English."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "e.g. 'bench press', 'plank'"}},
            "required": ["query"],
        },
    },
    {
        "name": "update_athlete_profile",
        "description": (
            "Saves facts the athlete has TOLD you about themselves, so you never have to ask "
            "again. Send only the fields that changed. Never store something you concluded or "
            "guessed - only what they said. Values outside the allowed ones are rejected and "
            "reported back to you."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sports": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["running", "cycling", "swimming", "strength", "walking",
                                 "hiking", "hiit", "yoga", "mobility", "other"],
                    },
                },
                "experience": {"type": "string", "enum": ["beginner", "intermediate", "advanced"]},
                "training_days": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["sunday", "monday", "tuesday", "wednesday",
                                 "thursday", "friday", "saturday"],
                    },
                    "description": "The days they CAN train, not the days a plan uses.",
                },
                "max_session_minutes": {"type": "integer"},
                "equipment": {"type": "string", "description": "In their words, e.g. 'חדר כושר מלא', 'משקולות בבית'."},
                "pool_length_m": {"type": "integer"},
                "ftp_watts": {"type": "integer"},
                "limitations": {
                    "type": "string",
                    "description": "Injuries or limits exactly as they described them. Never a diagnosis.",
                },
            },
        },
    },
    {
        "name": "get_activity_splits",
        "description": (
            "The inside of one workout. For a swim: every set the watch recorded (a 4x100 is "
            "four intervals with the rests between), each interval's time, pace per 100 m, "
            "heart rate, stroke and SWOLF, the time of every pool length in it, and the time of "
            "each 100 m swum. For other sports: the per-km (or per-split) times and the laps. "
            "Use it whenever the athlete asks how a set, a length, an interval or a kilometre "
            "went. Takes the activity's id from get_recent_activities."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"activity_id": {"type": "integer"}},
            "required": ["activity_id"],
        },
    },
    {
        "name": "remember",
        "description": (
            "Saves one short fact the athlete told you that matters for future coaching and "
            "does not fit the profile fields - a preference, a constraint, an event. Example: "
            "'מעדיף לרוץ בבוקר לפני העבודה'. One fact per call, in Hebrew, under 300 characters. "
            "Never save your own conclusions or anything they did not say. The athlete can see "
            "and delete every note."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"note": {"type": "string"}},
            "required": ["note"],
        },
    },
]


def _metric_to_dict(metric: DailyMetric) -> dict:
    """Compact projection - only fields worth spending context tokens on."""
    fields = {
        **clock.describe_day(metric.date),
        "sleep_minutes": metric.sleep_duration_minutes,
        "deep_sleep_minutes": metric.deep_sleep_minutes,
        "rem_sleep_minutes": metric.rem_sleep_minutes,
        "sleep_score": metric.sleep_score,
        "sleep_score_qualifier": metric.sleep_score_qualifier,
        # Absent unless Pulse Ox during sleep is on in the watch.
        "avg_spo2": metric.avg_spo2,
        "lowest_spo2": metric.lowest_spo2,
        "sleep_respiration_avg": metric.avg_sleep_respiration,
        "sleep_respiration_lowest": metric.lowest_sleep_respiration,
        "restless_moments": metric.restless_moments,
        "body_battery_charged_overnight": metric.sleep_body_battery_change,
        "bedtime": metric.sleep_start_local.strftime("%H:%M") if metric.sleep_start_local else None,
        "wake_time": metric.sleep_end_local.strftime("%H:%M") if metric.sleep_end_local else None,
        "resting_heart_rate": metric.resting_heart_rate,
        "max_heart_rate": metric.max_heart_rate,
        "hrv": metric.avg_hrv,
        "hrv_status": metric.hrv_status,
        "vo2_max": metric.vo2_max,
        "steps": metric.steps,
        "active_calories": metric.active_calories,
        # Total daily expenditure, BMR included. Never sent before, and
        # without it the coach cannot reason about a calorie balance at all.
        "total_calories": metric.total_calories,
        "distance_meters": metric.distance_meters,
        "avg_stress": metric.avg_stress_level,
        "body_battery_high": metric.body_battery_high,
        "body_battery_low": metric.body_battery_low,
        "intensity_minutes": (metric.moderate_intensity_minutes or 0) + (metric.vigorous_intensity_minutes or 0),
        # Garmin's own load figures. acute is ~7 days, chronic ~28, and the
        # ratio between them is what makes a week heavy or light *for this
        # person* - the same 300 means overreaching for one user and a taper
        # for another, which raw distance and duration cannot express.
        "training_load_acute_7d": metric.training_load_acute,
        "training_load_chronic_28d": metric.training_load_chronic,
        "training_status": metric.training_status,
        "load_balance": metric.load_balance,
        "readiness_score": metric.training_readiness_score,
        "readiness_level": metric.training_readiness_level,
        "recovery_time_minutes": metric.recovery_time_minutes,
        # Garmin's predicted finish times in seconds. The most direct answer
        # to "am I on track for my goal" the data contains.
        "race_predict_5k_seconds": metric.race_predict_5k_seconds,
        "race_predict_10k_seconds": metric.race_predict_10k_seconds,
        "race_predict_half_seconds": metric.race_predict_half_seconds,
        "race_predict_marathon_seconds": metric.race_predict_marathon_seconds,
    }
    # Dropping nulls keeps tool results small and stops the model from
    # reading "sleep_minutes: null" as "slept 0 hours".
    return {key: value for key, value in fields.items() if value is not None}


def _activity_to_dict(activity: Activity) -> dict:
    result = {
        # For get_activity_splits: the way into one workout's sets and laps.
        "id": activity.id,
        "type": activity.activity_type,
        "name": activity.activity_name,
        # Only sent for manual rows - a "source": "garmin" on every activity
        # would be tokens spent restating the default. Its presence is the
        # signal that the missing fields below are missing by nature.
        "manually_entered": True if activity.source == SOURCE_MANUAL else None,
        # How hard a manual workout felt (1-10); its load estimate rests on it.
        "perceived_effort": activity.perceived_effort,
        # The watch's own start time (Garmin's startTimeLocal), with the day
        # named here rather than left for the model to work out.
        **clock.describe_day(activity.start_time.date()),
        "start_time": activity.start_time.strftime("%H:%M"),
        # The watch's timer time, as the watch shows it - the coach quotes
        # it back, and "35.5 minutes" next to a watch saying 35:29.8 reads as a mismatch.
        "duration": watch_time(timer_seconds(activity)),
        "distance_meters": activity.distance_meters,
        "avg_heart_rate": activity.avg_heart_rate,
        "max_heart_rate": activity.max_heart_rate,
        "calories": activity.calories,
    }
    result["pace_per_km"] = mm_ss(pace_seconds(activity))
    return {key: value for key, value in result.items() if value is not None}


def activity_splits(session: Session, user_id: int, activity_id) -> dict:
    """The tool behind get_activity_splits - only ever the member's own workout."""
    from app.services.swim_splits import is_swim, swim_breakdown

    activity = session.get(Activity, activity_id) if isinstance(activity_id, int) else None
    if activity is None or activity.user_id != user_id:
        return {"error": "No such workout for this athlete. Take the id from get_recent_activities."}
    if not activity.detail:
        if activity.garmin_activity_id is None:
            return {"error": "This workout was entered by hand, so there are no splits."}
        # Fetched once per workout, in the background; usually ready within a minute.
        from app.celery_app import celery_app

        celery_app.send_task("app.tasks.fetch_activity_detail_task", args=[activity.id])
        return {"status": "loading", "message": "The splits are being fetched from Garmin. Ask again in a minute."}
    if is_swim(activity):
        return {"workout": _activity_to_dict(activity), "swim": swim_breakdown(activity) or {}}
    detail = activity.detail
    return {
        "workout": _activity_to_dict(activity),
        "split_meters": detail.get("split_meters"),
        "splits": [
            {"n": s["index"], "meters": s["meters"], "time": mm_ss(s["seconds"]), "pace": mm_ss(s["pace"]),
             "avg_hr": s.get("avg_hr")}
            for s in detail.get("splits") or []
        ],
        "laps": [
            {"n": lap.get("index"), "meters": lap.get("meters"), "time": mm_ss(lap.get("seconds")),
             "avg_hr": lap.get("avg_hr")}
            for lap in detail.get("laps") or []
        ],
    }


def fetch_daily_metrics(session: Session, user_id: int, days: int) -> list[dict]:
    days = max(1, min(days, 60))
    cutoff = clock.today() - timedelta(days=days)
    metrics = session.exec(
        select(DailyMetric)
        .where(DailyMetric.user_id == user_id, DailyMetric.date >= cutoff)
        .order_by(col(DailyMetric.date).desc())
    ).all()
    return [_metric_to_dict(metric) for metric in metrics]


def fetch_activities(session: Session, user_id: int, limit: int) -> list[dict]:
    limit = max(1, min(limit, 30))
    activities = session.exec(
        select(Activity)
        .where(Activity.user_id == user_id)
        .order_by(col(Activity.start_time).desc())
        .limit(limit)
    ).all()
    return [_activity_to_dict(activity) for activity in activities]


def fetch_training_plans(session: Session, user_id: int) -> list[dict]:
    """
    Plans with their weekly schedule attached, shared by the coach tool and
    the daily summary so both see exactly the same thing - a summary that
    disagreed with what the coach just said would be worse than no summary.
    """
    plans = session.exec(select(TrainingPlan).where(TrainingPlan.user_id == user_id)).all()

    result = []
    for plan in plans:
        sessions = session.exec(
            select(PlanSession)
            .where(PlanSession.plan_id == plan.id)
            .order_by(col(PlanSession.day_of_week))
        ).all()
        result.append(
            {
                "discipline": plan.discipline,
                "plan": plan.plan,
                # A proposal the user has not accepted yet. The coach needs to
                # know the difference: one is what they are doing, the other
                # is what was suggested.
                "status": "active" if plan.is_active else "awaiting_approval",
                "updated_at": plan.updated_at.isoformat(),
                "week": [
                    {
                        "day": DAY_KEYS[s.day_of_week],
                        "day_he": DAY_NAMES_HE[s.day_of_week],
                        "title": s.title,
                        "details": s.details,
                        "is_rest": s.is_rest,
                        "target_distance_km": s.target_distance_km,
                        "target_duration_minutes": s.target_duration_minutes,
                        "target_pace": s.target_pace,
                    }
                    for s in sessions
                ],
            }
        )
    return result


def fetch_personal_records(session: Session, user_id: int) -> list[dict]:
    """
    The stored records, shaped for the model.

    Both the raw value and the formatted string go out. The formatted one is
    what a reply should quote, so the model never has to turn 1310.3 seconds
    into 21:50 itself and get it wrong; the raw one with its unit and
    direction is what makes a comparison possible at all.
    """
    rows = session.exec(
        select(PersonalRecord).where(PersonalRecord.user_id == user_id)
    ).all()

    result = []
    for row in rows:
        meta = record_meta(row.record_type)
        if meta is None:
            continue
        _, sport, label_he, unit, lower_is_better = meta
        result.append(
            {
                "record_type": row.record_type,
                "sport": sport,
                "label_he": label_he,
                "value": row.value,
                "value_text": format_value(row.record_type, row.value),
                "unit": unit,
                "lower_is_better": lower_is_better,
                "achieved_at": row.achieved_at.isoformat() if row.achieved_at else None,
            }
        )
    return result


def fetch_calorie_status(session: Session, user: User, days: int = 7) -> dict:
    """
    Intake against measured burn, shared by the coach tool and the daily
    summary so the two can never disagree - the same reason
    fetch_training_plans is shared.

    A day with no burn figure carries burn: null and burn_source: "none"
    rather than a zero. Zero would read as "burned nothing", which is a
    claim, where null is the absence of one.
    """
    if user.daily_calorie_target is None:
        return {"tracking": False}

    days = max(1, min(days, 30))
    today = clock.today()
    entries = []
    for offset in range(days):
        day = today - timedelta(days=offset)
        burned, source = burned_on(session, user.id, day)
        entry = {
            "date": day.isoformat(),
            "consumed": consumed_on(session, user.id, day),
            "burned": burned,
            "burn_source": source,
        }
        if is_burn_provisional(day, source):
            entry["burn_provisional"] = True
        entries.append(entry)

    return {
        "tracking": True,
        "daily_target": user.daily_calorie_target,
        "days": entries,
    }


def fetch_meal_plan(session: Session, user_id: int) -> Optional[dict]:
    plan = session.exec(select(MealPlan).where(MealPlan.user_id == user_id)).first()
    if plan is None:
        return None

    options = session.exec(
        select(MealOption).where(MealOption.plan_id == plan.id)
    ).all()

    meals: dict[str, list] = {}
    for option in options:
        meals.setdefault(option.meal_slot, []).append(
            {
                "title": option.title,
                "description": option.description,
                "calories": option.calories,
            }
        )

    return {
        "target_calories": plan.target_calories,
        "approach": plan.approach,
        "updated_at": plan.updated_at.isoformat(),
        "meals": meals,
    }


def _execute_tool(session: Session, user: User, name: str, tool_input: dict) -> str:
    """Runs one tool and returns its result as a JSON string for the API."""
    if name == "get_recent_daily_metrics":
        return json.dumps(fetch_daily_metrics(session, user.id, tool_input.get("days", 7)), ensure_ascii=False)

    if name == "get_recent_activities":
        return json.dumps(fetch_activities(session, user.id, tool_input.get("limit", 10)), ensure_ascii=False)

    if name == "get_activity_splits":
        return json.dumps(activity_splits(session, user.id, tool_input.get("activity_id")), ensure_ascii=False)

    if name == "get_training_goal":
        race = goal_race.get(session, user.id)
        return json.dumps({
            "goal": user.training_goal,
            "goal_race": None if race is None else {
                "name": race.name, "date": race.race_date.isoformat(),
                "days_left": (race.race_date - clock.today()).days,
                "distance_m": race.distance_m, "target_seconds": race.target_seconds,
            },
        }, ensure_ascii=False)

    if name == "set_training_goal":
        user.training_goal = tool_input.get("goal")
        session.add(user)
        session.commit()
        return json.dumps({"saved": True, "goal": user.training_goal}, ensure_ascii=False)

    if name == "get_training_plans":
        # updated_at travels with each plan: a plan written five weeks ago
        # should be revised against what the user has actually done since,
        # not recited as though it were still current.
        return json.dumps({"plans": fetch_training_plans(session, user.id)}, ensure_ascii=False)

    if name == "set_training_plan":
        discipline = tool_input.get("discipline")
        # A proposal, not the user's plan. It stays inactive until they press
        # approve, so revising it repeatedly during one conversation updates
        # the same draft and never disturbs the plan they are following.
        existing = session.exec(
            select(TrainingPlan).where(
                TrainingPlan.user_id == user.id,
                TrainingPlan.discipline == discipline,
                TrainingPlan.is_active == False,  # noqa: E712
            )
        ).first()
        if existing is None:
            existing = TrainingPlan(
                user_id=user.id,
                discipline=discipline,
                plan=tool_input.get("plan"),
                is_active=False,
            )
        else:
            existing.plan = tool_input.get("plan")
            existing.updated_at = datetime.now(timezone.utc)
        session.add(existing)
        session.commit()
        session.refresh(existing)

        sessions = tool_input.get("sessions")
        if sessions is not None:
            # Replace rather than merge. A revised week is a whole week - the
            # model sends the new schedule entire, and merging would leave
            # sessions from the old one stranded on days the new plan
            # deliberately left empty.
            session.exec(
                delete(PlanSession).where(
                    PlanSession.user_id == user.id,
                    PlanSession.plan_id == existing.id,
                )
            )
            for item in sessions:
                day = item.get("day")
                if day not in DAY_KEYS:
                    continue
                session.add(
                    PlanSession(
                        user_id=user.id,
                        plan_id=existing.id,
                        day_of_week=DAY_KEYS.index(day),
                        title=item.get("title") or "",
                        details=item.get("details"),
                        is_rest=bool(item.get("is_rest")),
                        target_distance_km=item.get("target_distance_km"),
                        target_duration_minutes=item.get("target_duration_minutes"),
                        target_pace=item.get("target_pace"),
                    )
                )
            session.commit()

        return json.dumps(
            {"saved": True, "discipline": discipline, "sessions": len(sessions or [])},
            ensure_ascii=False,
        )

    if name == "delete_training_plan":
        existing = session.exec(
            select(TrainingPlan).where(
                TrainingPlan.user_id == user.id,
                TrainingPlan.discipline == tool_input.get("discipline"),
            )
        ).first()
        if existing is not None:
            # Sessions first: they carry a foreign key to the plan, and there
            # is no ON DELETE CASCADE to fall back on.
            session.exec(delete(PlanSession).where(PlanSession.plan_id == existing.id))
            session.delete(existing)
            session.commit()
        return json.dumps({"deleted": existing is not None}, ensure_ascii=False)

    if name == "get_personal_records":
        return json.dumps(
            {"records": fetch_personal_records(session, user.id)}, ensure_ascii=False
        )

    if name == "get_calorie_status":
        return json.dumps(
            fetch_calorie_status(session, user, tool_input.get("days", 7)), ensure_ascii=False
        )

    if name == "get_meal_plan":
        plan = fetch_meal_plan(session, user.id)
        return json.dumps(plan or {"plan": None}, ensure_ascii=False)

    if name == "set_meal_plan":
        existing = session.exec(select(MealPlan).where(MealPlan.user_id == user.id)).first()
        if existing is None:
            existing = MealPlan(
                user_id=user.id,
                approach=tool_input.get("approach", ""),
                target_calories=tool_input.get("target_calories", 0),
            )
        else:
            existing.approach = tool_input.get("approach", existing.approach)
            existing.target_calories = tool_input.get("target_calories", existing.target_calories)
            existing.updated_at = datetime.now(timezone.utc)
        session.add(existing)
        session.commit()
        session.refresh(existing)

        # Replace rather than merge, the same rule set_training_plan follows:
        # a revised plan is a whole plan, and merging would strand options in
        # slots the new one deliberately emptied.
        session.exec(
            delete(MealOption).where(
                MealOption.user_id == user.id,
                MealOption.plan_id == existing.id,
            )
        )
        for item in tool_input.get("meals") or []:
            slot = item.get("slot")
            if slot not in MEAL_SLOTS:
                continue
            session.add(
                MealOption(
                    user_id=user.id,
                    plan_id=existing.id,
                    meal_slot=slot,
                    title=item.get("title") or "",
                    description=item.get("description"),
                    calories=item.get("calories"),
                )
            )
        session.commit()
        return json.dumps(
            {"saved": True, "meals": len(tool_input.get("meals") or [])}, ensure_ascii=False
        )

    if name == "delete_meal_plan":
        existing = session.exec(select(MealPlan).where(MealPlan.user_id == user.id)).first()
        if existing is not None:
            # Children first - they hold a foreign key and there is no
            # ON DELETE CASCADE behind it.
            session.exec(delete(MealOption).where(MealOption.plan_id == existing.id))
            session.delete(existing)
            session.commit()
        return json.dumps({"deleted": existing is not None}, ensure_ascii=False)

    if name == "get_athlete_profile":
        return json.dumps(profile_as_dict(session, user.id), ensure_ascii=False)

    if name == "build_workout":
        tool_input = dict(tool_input or {})
        replaces = tool_input.pop("replaces_workout_id", None)
        reason = tool_input.pop("change_reason", None)
        workout, errors = parse_workout(tool_input)
        if workout is None:
            return json.dumps(
                {"saved": False, "errors": errors[:15], "hint": "Fix these and call build_workout again."},
                ensure_ascii=False,
            )
        warnings = []
        uses_ftp = any(
            getattr(getattr(step, "target", None), "type", None) == "power_ftp_pct"
            for item in workout.steps
            for step in (getattr(item, "steps", None) or [item])
        )
        if uses_ftp and not user_ftp(session, user.id):
            warnings.append("No FTP in the profile: the watch needs watts. Ask for their FTP, or use 'power' in watts.")
        row = save_workout(
            session, user.id, workout, replaces=replaces if isinstance(replaces, int) else None,
            reason=reason[:200] if isinstance(reason, str) else None,
        )
        return json.dumps(
            {
                "saved": True,
                "workout_id": row.id,
                "preview": describe_workout(workout),
                "can_send_to_watch": can_send_to_watch(user, workout.sport),
                "warnings": warnings,
            },
            ensure_ascii=False,
        )

    if name == "build_week":
        return json.dumps(_build_week(session, user, (tool_input or {}).get("workouts") or []), ensure_ascii=False)

    if name == "get_training_schedule":
        offset = (tool_input or {}).get("week_offset", 0)
        offset = offset if isinstance(offset, int) and -4 <= offset <= 2 else 0
        return json.dumps(schedule_as_dict(session, user.id, offset), ensure_ascii=False, default=str)

    if name == "correct_workout_match":
        activity_id, workout_id = (tool_input or {}).get("activity_id"), (tool_input or {}).get("workout_id")
        if not isinstance(activity_id, int) or not isinstance(workout_id, (int, type(None))):
            return json.dumps({"saved": False, "error": "activity_id and workout_id must be ids from get_training_schedule"})
        result = workout_log.set_match(session, user.id, activity_id, workout_id)
        if result is None:
            return json.dumps({"saved": False, "error": "no such performed workout, or no such approved workout"})
        return json.dumps({"saved": True, "against_plan": workout_log.comparison(result) or "extra"}, ensure_ascii=False)

    if name == "search_exercises":
        return json.dumps({"exercises": search_exercises(str((tool_input or {}).get("query", "")))}, ensure_ascii=False)

    if name in {t["name"] for t in PROGRAM_TOOLS}:
        return json.dumps(_program_tool(session, user, name, tool_input), ensure_ascii=False, default=str)

    if name == "get_waiting_proposals":
        return json.dumps(coach_memory.waiting_proposals(session, user.id), ensure_ascii=False, default=str)

    if name == "get_readiness_today":
        return json.dumps(readiness.snapshot(session, user.id, clock.today()), ensure_ascii=False)

    if name == "get_health_alerts":
        return json.dumps(health_overview(session, user.id), ensure_ascii=False)

    if name == "update_athlete_profile":
        saved, rejected = update_profile(session, user.id, tool_input or {})
        return json.dumps({"saved": saved, "rejected": rejected}, ensure_ascii=False)

    if name == "remember":
        ok, reason = add_note(session, user.id, tool_input.get("note", ""))
        result = {"saved": ok, "reason": reason}
        if reason == "full":
            result["hint"] = "The note list is full. Tell the athlete they can remove old ones from /profile."
        return json.dumps(result, ensure_ascii=False)

    return json.dumps({"error": f"unknown tool {name}"})


# --------------------------------------------------------------------------
# Conversation
# --------------------------------------------------------------------------


def _load_history(session: Session, user_id: int) -> list[dict]:
    rows = session.exec(
        select(ChatMessage)
        .where(ChatMessage.user_id == user_id)
        .order_by(col(ChatMessage.created_at).desc())
        .limit(CHAT_HISTORY_LIMIT)
    ).all()
    # Query was newest-first (so the LIMIT keeps the *recent* ones); the API
    # needs oldest-first.
    history = [{"role": row.role, "content": row.content} for row in reversed(rows)]

    # The coach's unprompted messages (post-workout, alerts) are stored as
    # assistant turns, so the window can now begin with one - and the API
    # requires a conversation to open with the user. Drop the leading ones;
    # the most recent of them still sit later in the window.
    while history and history[0]["role"] == "assistant":
        history.pop(0)
    return history


def _program_tool(session: Session, user: User, name: str, tool_input: dict) -> dict:
    if not workout_log.checks_open(user.telegram_chat_id):
        return {"error": "programs are not open to this athlete yet"}
    if name == "get_training_history":
        return training_history.history(
            session, user.id, tool_input.get("by", "month"), tool_input.get("periods"), clock.today()
        )
    if name == "propose_training_program":
        # Injected fields and the like are refused by the schema, not dropped.
        try:
            row = training_program.propose(session, user.id, tool_input)
        except training_program.ProgramError as exc:
            return {"saved": False, "errors": exc.errors[:20], "hint": "Nothing was saved. Fix these and call it again."}
        return {
            "saved": True, "status": "waiting_for_approval", "weeks": row.weeks, "starting_point": row.starting_point,
            "athlete_sees": "The program below your reply, with one approval button.",
        }
    if name == "end_training_program":
        return {"ended": training_program.end(session, user.id)}
    found = {"active": training_program.active(session, user.id), "proposed": training_program.proposed(session, user.id)}
    return {k: training_program.as_dict(v, clock.today()) if v else None for k, v in found.items()}


MAX_DAYS_IN_WEEK_PROPOSAL = 13


def _build_week(session: Session, user: User, items: list) -> dict:
    today = clock.today()
    parsed, errors = [], []
    for index, item in enumerate(items[:14], start=1):
        workout, problems = parse_workout(item if isinstance(item, dict) else {})
        label = f"workout {index}"
        if workout is None:
            errors += [f"{label}: {p}" for p in problems]
            continue
        if workout.date is None:
            errors.append(f"{label}: every workout in a week needs a date")
        elif not today <= workout.date <= today + timedelta(days=MAX_DAYS_IN_WEEK_PROPOSAL):
            errors.append(f"{label}: date {workout.date} must be between {today} and {MAX_DAYS_IN_WEEK_PROPOSAL} days ahead")
        else:
            parsed.append(workout)
    if not items:
        errors.append("workouts is empty")
    if errors:
        return {"saved": False, "errors": errors[:20], "hint": "Nothing was saved. Fix these and call build_week again."}

    proposal_id, rows = save_week(session, user.id, parsed)
    return {
        "saved": True,
        "proposal_id": proposal_id,
        "week": [
            {
                "workout_id": row.id,
                "date": row.scheduled_for.isoformat(),
                "sport": row.sport,
                "name": row.name,
                "can_send_to_watch": can_send_to_watch(user, row.sport),
            }
            for row in rows
        ],
        "athlete_sees": "A day-by-day summary below your reply, with buttons to review each workout.",
    }


def _text_of(response) -> str:
    return "".join(block.text for block in response.content if block.type == "text").strip()


def _store_message(
    session: Session, user_id: int, role: str, content: str, channel: str = CHANNEL_TELEGRAM,
    created_at: datetime | None = None,
) -> None:
    stamp = {"created_at": created_at} if created_at else {}
    session.add(ChatMessage(user_id=user_id, role=role, content=content, channel=channel, **stamp))
    session.commit()


def chat_with_coach(
    session: Session, user: User, user_message: str, channel: str = CHANNEL_TELEGRAM,
    on_text: Optional[Callable[[str], None]] = None,
) -> tuple[str, set[str]]:
    """
    One conversational turn: replays recent history, lets Claude call data
    tools as needed, persists both sides, and returns the reply text plus the
    names of the tools that ran.

    The caller needs the tool names to know a training plan was proposed, so
    it can offer the approve button. Inferring that from the reply text would
    mean pattern-matching prose the model is free to word however it likes.

    `on_text` is given the answer as it is written. Words said on the way to a
    tool are not the answer: they are taken back with an empty text.
    """
    started = time.monotonic()
    # When the question arrived. Both sides are stored at the end of the turn,
    # but what the coach builds on the way is stamped as it is built - and the
    # website shows that after the question that asked for it.
    asked_at = datetime.now(timezone.utc)
    tools_used: set[str] = set()
    client = _client()
    # `channel` only labels the two stored rows. The history replayed below
    # is every channel's, on purpose: that is what lets a conversation begun
    # in Telegram continue on the website, and the other way round.

    history = _load_history(session, user.id)

    # Today's date is prepended to the *user turn*, never to the system
    # prompt: the system prompt is the cached prefix, and a date inside it
    # would change daily and silently destroy every cache hit.
    now = clock.today()
    dated_message = f"[היום: {clock.day_name(now)}, {now.isoformat()}]\n{user_message}"
    messages: list[dict] = history + [{"role": "user", "content": dated_message}]

    # Programs are open to some athletes first; the rest are sent what they always were.
    programs = workout_log.checks_open(user.telegram_chat_id)
    system = [
        {
            "type": "text",
            "text": COACH_SYSTEM_PROMPT + (PROGRAM_PROMPT if programs else ""),
            # The system prompt + tool definitions are identical on every
            # request, so caching them turns the largest fixed part of the
            # input into a ~90% cheaper cache read.
            "cache_control": {"type": "ephemeral"},
        }
    ]
    # The athlete's profile goes in a second block, *after* the cache point.
    # It differs per user and changes over time; inside the cached block it
    # would make every user's prefix unique and every edit a cache miss.
    profile_block = profile_prompt_block(session, user.id)
    memory = coach_memory.memory_block_safely(session, user.id)
    system.append({"type": "text", "text": "\n\n".join(
        part for part in (gender.coach_line(gender.of(session, user.id)), profile_block, memory) if part
    )})
    if memory:
        # A cache point of its own: it changes between turns, but every tool
        # round of this one sends it again.
        system[-1]["cache_control"] = {"type": "ephemeral"}

    def ask(**extra):
        left = TURN_SECONDS - (time.monotonic() - started)
        return _call_claude(
            client,
            session=session,
            user_id=user.id,
            kind="chat",
            model=model_for("chat"),
            max_tokens=CHAT_MAX_TOKENS,
            system=system,
            tools=TOOLS + PROGRAM_TOOLS if programs else TOOLS,
            messages=messages,
            output_config={"effort": "medium"},
            timeout=min(CLAUDE_TIMEOUT_SECONDS, max(LAST_CALL_SECONDS, left)),
            on_text=on_text,
            **extra,
        )

    response = None
    rounds_left = MAX_TOOL_ROUNDS
    while rounds_left and (response is None or time.monotonic() - started < TURN_ROUNDS_SECONDS):
        rounds_left -= 1
        response = ask()

        if response.stop_reason != "tool_use":
            break

        if on_text:
            on_text("")
        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            # Recorded before the call, not after: the caller offers the
            # approve button because a plan was *proposed*, and a tool that
            # raised still changed nothing the user needs to approve.
            tools_used.add(block.name)
            try:
                result = _execute_tool(session, user, block.name, block.input)
            except Exception:
                # First: after a database error nothing else in this turn could be
                # read or stored, and an answer already paid for would be lost.
                session.rollback()
                logger.exception("Tool %s failed for user %s", block.name, user.id)
                result = json.dumps({"error": "tool failed"})
            tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": result})
        messages.append({"role": "user", "content": tool_results})

    reply = _text_of(response)
    if response.stop_reason == "refusal":
        # The 5.5 models decline some requests outright; asking again with
        # tools off would only be declined again. Say so plainly instead.
        logger.info("Coach turn for user %s was declined by the model", user.id)
        reply = reply or "את זה אני לא יכול לענות 🙏 אפשר לשאול על האימונים, השינה או המדדים שלך."
    elif not reply or response.stop_reason in ("tool_use", "max_tokens"):
        # The turn ran out of rounds or of output with nothing said - the
        # athlete would see an error although the work (a saved workout, a
        # week) may well be done. One more call, tools off, says what it was.
        logger.warning("Coach turn for user %s ended with %s; asking for a wrap-up", user.id, response.stop_reason)
        if response.stop_reason == "end_turn":
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": WRAP_UP_REQUEST})
        # After "tool_use" the last message is already the tool results;
        # after "max_tokens" the cut-off answer is dropped and asked again.
        if on_text:
            on_text("")
        response = ask(tool_choice={"type": "none"})
        reply = _text_of(response) or reply
    if not reply:
        reply = "משהו השתבש בניסוח התשובה 🤔 תוכל לנסח את השאלה מחדש?"

    # Store the user's original text, not the date-prefixed version sent to
    # the API - the prefix is transport detail, and replaying old dates as
    # if current would confuse later turns.
    _store_message(session, user.id, "user", user_message, channel, asked_at)
    _store_message(session, user.id, "assistant", reply, channel)

    return reply, tools_used


def generate_daily_summary(session: Session, user: User) -> Optional[str]:
    """
    Produces the end-of-day summary. Unlike chat, this pre-fetches the data
    instead of exposing tools: the query is fixed and known ahead of time,
    so a tool round-trip would just add a second API call, latency and cost
    for no added flexibility.

    Returns None when there's nothing to summarize, so the caller can skip
    sending rather than deliver an empty-handed message.
    """
    client = _client()

    metrics = fetch_daily_metrics(session, user.id, days=7)
    activities = fetch_activities(session, user.id, limit=5)
    if not metrics and not activities:
        return None

    today_date = clock.today()
    today = today_date.isoformat()

    tomorrow_index = week_index(today_date + timedelta(days=1))

    # Approved plans only: telling someone what they have tomorrow according
    # to a plan they never accepted would be inventing a commitment.
    plans = [p for p in fetch_training_plans(session, user.id) if p["status"] == "active"]
    tomorrow_sessions = [
        {"discipline": plan["discipline"], **item}
        for plan in plans
        for item in plan["week"]
        if DAY_KEYS.index(item["day"]) == tomorrow_index
    ]

    # Only added when the user opted in, so a non-tracking user's payload is
    # byte-identical to what it was before calories existed.
    calorie_block = fetch_calorie_status(session, user, days=3)
    meal_plan = fetch_meal_plan(session, user.id) if calorie_block.get("tracking") else None

    payload = {
        "today": clock.describe_day(today_date),
        "goal": user.training_goal,
        "athlete": profile_as_dict(session, user.id),
        "daily_metrics_last_7_days": metrics,
        # The athlete's own normal and anything outside it, so the summary
        # can say "still recovering" with the same numbers the alert used.
        "health": health_overview(session, user.id),
        # The same computed verdict the app's readiness card shows, so the
        # advice for tomorrow cannot contradict the screen.
        "readiness": readiness.snapshot(session, user.id, today_date),
        "recent_activities": activities,
        # The whole plan, so adherence can be judged against what was
        # actually prescribed rather than a general sense of "enough".
        "training_plans": plans,
        # Pre-selected rather than left for the model to work out from the
        # day of week: getting tomorrow wrong is the one error that makes
        # this section worse than useless.
        "tomorrow": {
            "day": DAY_NAMES_HE[tomorrow_index],
            "sessions": tomorrow_sessions,
            # Dated workouts the athlete kept (in the bot or on the watch).
            "workouts": [
                {"sport": w.sport, "name": w.name, "on_watch": w.status == "sent"}
                for w in workout_log.still_to_do(session, user.id, scheduled_between(
                    session, user.id, today_date + timedelta(days=1), today_date + timedelta(days=1)))
            ],
        },
    }

    if calorie_block.get("tracking"):
        payload["calories"] = calorie_block
        if meal_plan is not None:
            payload["meal_plan"] = meal_plan

    response = _call_claude(
        client,
        session=session,
        user_id=user.id,
        kind="daily_summary",
        model=model_for("daily_summary"),
        max_tokens=LIGHT_MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": DAILY_SUMMARY_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": gender.coach_line(gender.of(session, user.id))},
        ],
        messages=[
            {
                "role": "user",
                "content": (
                    f"הנה הנתונים של המשתמש. כתוב את סיכום היום עבור {clock.day_name(today_date)}, {today}.\n\n"
                    f"{json.dumps(payload, ensure_ascii=False)}"
                ),
            }
        ],
        # Low effort on purpose: this is a short, templated message following
        # explicit rules, not an analysis problem - paying for deep reasoning
        # here would be waste on a message that goes out daily per user.
        output_config={"effort": "low"},
    )

    return "".join(block.text for block in response.content if block.type == "text").strip() or None


# The week ahead is decided by the code and sent right after the summary: two voices would confuse.
ON_PROGRAM_NOTE = (
    "יש לו תוכנית פעילה, והשבוע הבא נשלח בנפרד מיד אחרי הסיכום. סכם רק את מה שהיה: אל תציע אימונים, "
    "אל תציע לשנות או לעדכן את התוכנית, ואל תציע להשלים אימון שלא בוצע. ההתמקדות לשבוע הבא יכולה להיות שינה, התאוששות או אופן הביצוע.\n"
)


def generate_weekly_summary(session: Session, user: User, on_program: bool = False) -> Optional[str]:
    """
    The weekly message: a computed facts table plus a short read of it.

    The table is built in Python and never passes through the model - those
    numbers are already exact, and paying tokens to have them retyped would
    only introduce a chance of them coming back wrong. The model is given the
    same facts as structured data and asked for the one thing a template
    cannot produce: which of eight signals actually mattered this week, and
    what they mean together.

    Returns None when the week is empty, so the caller can stay quiet rather
    than send a summary of nothing.
    """
    facts = build_weekly_facts(session, user.id)

    week = facts["workouts"]["this_week"]
    if not week["count"] and facts["steps"]["this_week"] in (None, 0):
        return None

    table = format_weekly_facts(facts)

    client = _client()
    response = _call_claude(
        client,
        session=session,
        user_id=user.id,
        kind="weekly_summary",
        model=model_for("weekly_summary"),
        max_tokens=WEEKLY_MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": WEEKLY_SUMMARY_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": gender.coach_line(gender.of(session, user.id))},
        ],
        messages=[
            {
                "role": "user",
                "content": (
                    "הנה נתוני השבוע. כתוב את פסקת הסיכום.\n"
                    f"המטרה של המשתמש: {user.training_goal or 'לא הוגדרה'}\n"
                    f"{ON_PROGRAM_NOTE if on_program else ''}\n"
                    f"{json.dumps(facts, ensure_ascii=False)}"
                ),
            }
        ],
        # Medium, unlike the daily summary's low: connecting several weekly
        # signals into one reading is the actual work here, where the daily
        # message follows a template.
        output_config={"effort": "medium"},
    )

    paragraph = "".join(b.text for b in response.content if b.type == "text").strip()
    return f"{table}\n\n{paragraph}" if paragraph else table


def generate_post_workout_note(session: Session, user: User, facts: dict) -> Optional[str]:
    """
    The short coaching paragraph under a finished workout. The numbers are
    shown above it by Python (format_activity_detail), so the model only
    adds what they do not say on their own - and is told not to repeat them.

    Low effort, on the light model: one message per workout per user is the
    most frequent AI call the coach makes on its own initiative.
    """
    client = _client()
    response = _call_claude(
        client,
        session=session,
        user_id=user.id,
        kind="post_workout",
        model=model_for("post_workout"),
        max_tokens=LIGHT_MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": POST_WORKOUT_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": gender.coach_line(gender.of(session, user.id))},
        ],
        messages=[
            {
                "role": "user",
                "content": "הנה נתוני האימון. כתוב את ההודעה.\n\n" + json.dumps(facts, ensure_ascii=False),
            }
        ],
        output_config={"effort": "low"},
    )
    return "".join(b.text for b in response.content if b.type == "text").strip() or None


def generate_anomaly_note(session: Session, user: User, facts: dict) -> Optional[str]:
    """
    The personal paragraph in an anomaly alert: what it might mean, and what
    to do with the next few planned sessions. The numbers are shown above it
    by Python, and the "not medical advice" line below it - the model writes
    neither.
    """
    client = _client()
    response = _call_claude(
        client,
        session=session,
        user_id=user.id,
        kind="anomaly",
        model=model_for("anomaly"),
        max_tokens=LIGHT_MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": ANOMALY_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": gender.coach_line(gender.of(session, user.id))},
        ],
        messages=[
            {
                "role": "user",
                "content": "הנה מה שחרג. כתוב את ההודעה.\n\n" + json.dumps(facts, ensure_ascii=False, default=str),
            }
        ],
        output_config={"effort": "low"},
    )
    return "".join(b.text for b in response.content if b.type == "text").strip() or None
