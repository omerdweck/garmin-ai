"""
Formats already-synced data into ready-to-send Telegram messages.

Deliberately does NOT involve Claude: these are the "just show me my
numbers" buttons, and running them through an LLM would cost tokens per
tap to restate values we already have exactly. Claude is only for the
conversational path, where interpretation is the actual product.

All text here is Hebrew, since it's user-facing bot output (unlike code
comments, which stay English).
"""

import re
from datetime import date as date_type
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlmodel import Session, col, select

from app.core import clock
from app.models.activity import Activity
from app.services.activity_numbers import mm_ss, pace_seconds, timer_seconds, watch_time
from app.models.daily_metric import DailyMetric
from app.models.garmin_account import GarminAccount
from app.models.user import User

# Above this age, the watch itself is the reason the data looks stale - not
# our sync - so the user is told to sync the watch before anything else.
# 12 hours is deliberately forgiving: a watch synced last night still covers
# this morning's sleep, which is the metric people check first.
WATCH_STALE_HOURS = 12

# How far back to look for a metric that isn't recorded every day - a watch
# left on the charger leaves gaps in everything.
LOOKBACK_DAYS = 14

# VO2 max and fitness age get a longer window: Garmin only recalculates them
# after a qualifying activity (often weeks apart), and unlike sleep or
# stress they move slowly enough that a month-old reading is still true.
SLOW_METRIC_LOOKBACK_DAYS = 90

# Garmin's activityType.typeKey values are English snake_case; translate the
# common ones and fall back to the raw key for anything unmapped.
ACTIVITY_TYPE_LABELS = {
    "running": "🏃 ריצה",
    "treadmill_running": "🏃 ריצה (הליכון)",
    "trail_running": "⛰️ ריצת שטח",
    "cycling": "🚴 אופניים",
    "indoor_cycling": "🚴 אופניים (בית)",
    "lap_swimming": "🏊 שחייה",
    "open_water_swimming": "🏊 שחייה במים פתוחים",
    "strength_training": "🏋️ אימון כוח",
    "walking": "🚶 הליכה",
    "hiking": "🥾 טיול",
    "yoga": "🧘 יוגה",
    "cardio": "💪 קרדיו",
}

HRV_STATUS_LABELS = {
    "BALANCED": "מאוזן",
    "UNBALANCED": "לא מאוזן",
    "LOW": "נמוך",
    "POOR": "ירוד",
}


# Right-to-Left Mark. Prefixing a line with this pins its base direction to
# RTL, which is what stops Hebrew/English/number mixes from being visually
# reordered by the bidirectional algorithm - the original layout rendered
# "Body Battery: שיא 51" with the value jumping ahead of its own label.
RLM = "‏"


def _rtl(text: str) -> str:
    return f"{RLM}{text}"


def _humanize_age(delta: timedelta) -> str:
    """'לפני 3 שעות' / 'לפני יומיים' - Hebrew needs the dual form for 2."""
    minutes = int(delta.total_seconds() // 60)
    if minutes < 2:
        return "ממש עכשיו"
    if minutes < 60:
        return f"לפני {minutes} דקות"
    hours = minutes // 60
    if hours == 1:
        return "לפני שעה"
    if hours == 2:
        return "לפני שעתיים"
    # Hours all the way to 48, not 24: this line exists to justify a stale
    # watch, and "לפני 41 שעות" is both more actionable and more honest than
    # rounding that down to a single day. "אתמול" is avoided entirely - it is
    # a calendar word being asked to describe an elapsed duration, and at 41
    # hours it reads as roughly half the real gap.
    if hours < 48:
        return f"לפני {hours} שעות"
    days = hours // 24
    if days == 2:
        return "לפני יומיים"
    return f"לפני {days} ימים"


def _clock_time(stamp: datetime) -> str:
    """'היום ב־11:54' / 'אתמול ב־22:10' / 'ב־23/12 בשעה 17:52', in the member's local time."""
    local = stamp.astimezone(clock.LOCAL_TZ)
    days = (clock.today() - local.date()).days
    if days == 0:
        return f"היום ב־{local:%H:%M}"
    if days == 1:
        return f"אתמול ב־{local:%H:%M}"
    return f"ב־{local:%d/%m} בשעה {local:%H:%M}"


def format_watch_sync_line(session: Session, user_id: int, unchanged_since_last_try: bool = False) -> str:
    """
    The header every sync report opens with: when the *watch* last uploaded
    to Garmin, and a warning when that was long enough ago to explain missing
    data.

    This exists because "the bot didn't update" and "the watch didn't upload"
    look identical from the user's side, and only the second one is something
    they can fix. Without this line the honest answer - our sync worked, there
    was simply nothing new on Garmin's side - is invisible.

    Returns "" when we have never recorded an upload time, rather than
    guessing or showing a confusing placeholder.
    """
    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user_id)).first()
    if account is None or account.watch_last_upload_at is None:
        return ""

    stamp = account.watch_last_upload_at
    # Postgres gives these back naive; they were stored as UTC.
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)

    age = datetime.now(timezone.utc) - stamp
    when = f"{_humanize_age(age)}, {_clock_time(stamp)}"

    if age < timedelta(hours=WATCH_STALE_HOURS):
        line = _rtl(f"⌚ השעון הסתנכרן עם Garmin Connect {when}")
        if unchanged_since_last_try:
            # The person just asked for fresh numbers and none arrived: name
            # the one step that brings them, even when the gap is short.
            line += "\n" + _rtl(
                "לא הגיעו ממנו נתונים חדשים. אם חסר משהו, צריך לסנכרן את השעון ב־Garmin Connect ואז ללחוץ שוב על סנכרון."
            )
        return line + "\n\n"

    if unchanged_since_last_try:
        # The user did what the previous message asked and got the identical
        # warning back, which reads as a broken bot. It is not: Garmin only
        # has what the watch has sent it, and that upload can take minutes
        # to arrive. Saying so is the difference between "this is stuck" and
        # "this is waiting".
        return (
            _rtl(f"⏳ *עדיין לא הגיעו נתונים חדשים* (העלאה אחרונה {when})")
            + "\n"
            + _rtl(
                "אם בדיוק סנכרנת את השעון - זה יכול לקחת כמה דקות עד שגרמין מקבלים את הנתונים. "
                "נסה שוב בעוד קצת."
            )
            + "\n\n"
        )

    return (
        _rtl(f"⚠️ *השעון הסתנכרן עם Garmin Connect {when}*")
        + "\n"
        + _rtl(
            "פתח את אפליקציית Garmin Connect וסנכרן את השעון, המתן דקה, ואז לחץ סנכרון כאן שוב."
        )
        + "\n\n"
    )


def _format_minutes(minutes: Optional[int]) -> Optional[str]:
    if minutes is None:
        return None
    hours, mins = minutes // 60, minutes % 60
    return f"{hours} שעות ו-{mins} דקות" if mins else f"{hours} שעות"


def _date_note(value_date: Optional[date_type], reference: Optional[date_type]) -> str:
    """
    Marks a value that isn't from the most recent day. Rather than stamping
    every single line with a date (which was most of the visual clutter),
    only the stale ones say so - VO2 max is routinely weeks old, sleep
    shouldn't be.
    """
    if value_date is None or reference is None or value_date == reference:
        return ""
    return f" _({value_date.strftime('%d/%m')})_"


def _recent_metrics(session: Session, user_id: int, days: int = LOOKBACK_DAYS) -> list[DailyMetric]:
    """Most recent first, so callers can take [0] for latest or scan for the first non-null field."""
    cutoff = clock.today() - timedelta(days=days)
    return list(
        session.exec(
            select(DailyMetric)
            .where(DailyMetric.user_id == user_id, DailyMetric.date >= cutoff)
            .order_by(col(DailyMetric.date).desc())
        ).all()
    )


def _latest_value(metrics: list[DailyMetric], field: str) -> tuple[object, Optional[date_type]]:
    """
    Finds the most recent non-null value of `field` and the date it came
    from. Returning the date matters: showing a VO2 max from 3 weeks ago as
    if it were today's would be misleading.
    """
    for metric in metrics:
        value = getattr(metric, field)
        if value is not None:
            return value, metric.date
    return None, None


NO_DATA = "אין עדיין נתונים מסונכרנים 🤔\nנסה ללחוץ על 🔄 סנכרון."


def _trend_arrow(current: float, previous: Optional[float]) -> str:
    """
    A single value is hard to judge in isolation - "51" means nothing
    without knowing whether that's normal for you. Comparing to the
    preceding average turns each quick-lookup into something actionable.
    """
    if previous is None or previous == 0:
        return ""
    change = (current - previous) / previous
    if change > 0.05:
        return " ⬆️"
    if change < -0.05:
        return " ⬇️"
    return " ➡️"


def _average(metrics: list[DailyMetric], field: str) -> Optional[float]:
    values = [getattr(m, field) for m in metrics if getattr(m, field) is not None]
    return sum(values) / len(values) if values else None


def format_resting_heart_rate(session: Session, user_id: int) -> str:
    metrics = _recent_metrics(session, user_id)
    value, value_date = _latest_value(metrics, "resting_heart_rate")
    if value is None:
        return NO_DATA

    # Compare against the week before this reading, not including it.
    baseline = _average([m for m in metrics if m.date != value_date][:7], "resting_heart_rate")
    lines = [
        _rtl("❤️ *דופק מנוחה*"),
        "",
        _rtl(f"*{value}* פעימות בדקה{_trend_arrow(value, baseline)}"),
        _rtl(f"_נמדד {value_date.strftime('%d/%m')}_"),
    ]
    if baseline:
        lines.append(_rtl(f"_ממוצע השבוע האחרון: {baseline:.0f}_"))
    return "\n".join(lines)


def format_steps_today(session: Session, user_id: int) -> str:
    metrics = _recent_metrics(session, user_id)
    if not metrics:
        return NO_DATA

    today = metrics[0]
    if today.steps is None:
        return _rtl("👟 עדיין אין ספירת צעדים להיום 🤔\nייתכן שהשעון לא סונכרן עדיין.")

    baseline = _average(metrics[1:8], "steps")
    lines = [
        _rtl("👟 *צעדים*"),
        "",
        _rtl(f"*{today.steps:,}* צעדים{_trend_arrow(today.steps, baseline)}"),
    ]
    if today.distance_meters:
        lines.append(_rtl(f'_כ-{today.distance_meters / 1000:.2f} ק"מ_'))
    if baseline:
        lines.append(_rtl(f"_ממוצע יומי השבוע: {baseline:,.0f}_"))
    return "\n".join(lines)


def format_sleep(session: Session, user_id: int) -> str:
    metrics = _recent_metrics(session, user_id)
    minutes, sleep_date = _latest_value(metrics, "sleep_duration_minutes")
    if minutes is None:
        return NO_DATA

    night = next(m for m in metrics if m.date == sleep_date)
    baseline = _average([m for m in metrics if m.date != sleep_date][:7], "sleep_duration_minutes")

    lines = [
        _rtl("😴 *שינה*"),
        "",
        _rtl(f"*{_format_minutes(minutes)}*{_trend_arrow(minutes, baseline)}"),
        _rtl(f"_בלילה של {sleep_date.strftime('%d/%m')}_"),
        "",
    ]
    # Each line only when Garmin measured it - SpO2 in particular needs Pulse
    # Ox switched on in the watch, and a row of dashes would read as broken.
    details = []
    if night.sleep_score is not None:
        details.append(_rtl(f"⭐ ציון שינה — *{night.sleep_score}*"))
    if night.sleep_start_local and night.sleep_end_local:
        details.append(_rtl(
            f"🛏 {night.sleep_start_local.strftime('%H:%M')} ← {night.sleep_end_local.strftime('%H:%M')}"
        ))
    if night.avg_spo2 is not None:
        low = f" (מינימום {night.lowest_spo2:.0f}%)" if night.lowest_spo2 is not None else ""
        details.append(_rtl(f"🫁 SpO2 ממוצע — *{night.avg_spo2:.0f}%*{low}"))
    if night.avg_sleep_respiration is not None:
        details.append(_rtl(f"🌬 נשימה — *{night.avg_sleep_respiration:.0f}* לדקה"))
    if night.sleep_body_battery_change is not None:
        details.append(_rtl(f"🔋 Body Battery בלילה — *{int(night.sleep_body_battery_change):+d}*"))
    if details:
        lines.extend(details)
        lines.append("")
    stages = []
    if night.deep_sleep_minutes is not None:
        stages.append(_rtl(f"🌊 עמוקה — *{night.deep_sleep_minutes}* דקות"))
    if night.rem_sleep_minutes is not None:
        stages.append(_rtl(f"💭 REM — *{night.rem_sleep_minutes}* דקות"))
    if night.light_sleep_minutes is not None:
        stages.append(_rtl(f"☁️ קלה — *{night.light_sleep_minutes}* דקות"))
    if night.awake_minutes is not None:
        stages.append(_rtl(f"👁 ערות — *{night.awake_minutes}* דקות"))
    lines.extend(stages)

    if baseline:
        lines.append("")
        lines.append(_rtl(f"_ממוצע השבוע: {_format_minutes(int(baseline))}_"))
    return "\n".join(lines)


def format_last_activity(session: Session, user_id: int) -> str:
    activity = session.exec(
        select(Activity).where(Activity.user_id == user_id).order_by(col(Activity.start_time).desc())
    ).first()
    if activity is None:
        return _rtl("🏃 עדיין לא נמצאו אימונים 🤔\nנסה ללחוץ על 🔄 סנכרון.")

    label = ACTIVITY_TYPE_LABELS.get(activity.activity_type or "", activity.activity_type or "אימון")
    days_ago = (clock.today() - activity.start_time.date()).days
    when = "היום" if days_ago == 0 else "אתמול" if days_ago == 1 else f"לפני {days_ago} ימים"

    lines = [
        _rtl("🏃 *האימון האחרון*"),
        "",
        _rtl(f"*{label}*"),
        _rtl(f"_{when} · {activity.start_time.strftime('%d/%m %H:%M')}_"),
        "",
    ]
    if activity.duration_seconds:
        lines.append(_rtl(f"⏱ משך — *{watch_time(timer_seconds(activity))}*"))
    if activity.distance_meters:
        lines.append(_rtl(f'📏 מרחק — *{activity.distance_meters / 1000:.2f}* ק"מ'))
    pace = mm_ss(pace_seconds(activity))
    if pace:
        lines.append(_rtl(f'⚡ קצב — *{pace}* לק"מ'))
    if activity.avg_heart_rate:
        max_hr = f" (שיא {int(activity.max_heart_rate)})" if activity.max_heart_rate else ""
        lines.append(_rtl(f"❤️ דופק ממוצע — *{int(activity.avg_heart_rate)}*{max_hr}"))
    if activity.calories:
        lines.append(_rtl(f"🔥 קלוריות — *{int(activity.calories)}*"))
    return "\n".join(lines)


def format_recovery(session: Session, user_id: int) -> str:
    metrics = _recent_metrics(session, user_id)
    if not metrics:
        return NO_DATA

    lines = [_rtl("🔋 *התאוששות*"), ""]

    hrv, hrv_date = _latest_value(metrics, "avg_hrv")
    if hrv is not None:
        status, _ = _latest_value(metrics, "hrv_status")
        baseline = _average([m for m in metrics if m.date != hrv_date][:7], "avg_hrv")
        status_text = f" · {HRV_STATUS_LABELS.get(status, status)}" if status else ""
        lines.append(_rtl(f"💓 HRV — *{hrv}*{status_text}{_trend_arrow(hrv, baseline)}"))

    high, bb_date = _latest_value(metrics, "body_battery_high")
    if high is not None:
        low, _ = _latest_value(metrics, "body_battery_low")
        value = f"{low}–{high}" if low is not None else f"{high}"
        lines.append(_rtl(f"🔋 Body Battery — *{value}*"))

    stress, stress_date = _latest_value(metrics, "avg_stress_level")
    if stress is not None:
        baseline = _average([m for m in metrics if m.date != stress_date][:7], "avg_stress_level")
        lines.append(_rtl(f"😰 סטרס ממוצע — *{stress}*{_trend_arrow(stress, baseline)}"))

    slow = _recent_metrics(session, user_id, days=SLOW_METRIC_LOOKBACK_DAYS)
    vo2, vo2_date = _latest_value(slow, "vo2_max")
    if vo2 is not None:
        lines.append(_rtl(f"🫁 VO₂ max — *{vo2:.1f}*{_date_note(vo2_date, metrics[0].date)}"))

    load_lines = _training_load_lines(metrics)
    if load_lines:
        lines += ["", _rtl("*עומס אימונים*")] + load_lines

    if len(lines) == 2:
        return NO_DATA
    return "\n".join(lines)


# Garmin's readiness bands, and its training-status feedback constants. Only
# the phrases actually seen in practice are mapped; anything unmapped falls
# through as the raw constant rather than being hidden, so a new one shows up
# as something to add instead of silently disappearing.
READINESS_LABELS = {
    "VERY_LOW": "נמוכה מאוד",
    "LOW": "נמוכה",
    "MODERATE": "בינונית",
    "HIGH": "גבוהה",
    "VERY_HIGH": "גבוהה מאוד",
}

TRAINING_STATUS_LABELS = {
    "RECOVERY": "התאוששות",
    "MAINTAINING": "שמירה על הכושר",
    "PRODUCTIVE": "מתקדם",
    "PEAKING": "בשיא",
    "OVERREACHING": "עומס יתר",
    "UNPRODUCTIVE": "לא אפקטיבי",
    "DETRAINING": "ירידה בכושר",
    "STRAINED": "מאומץ",
    "NO_STATUS": "אין נתון",
}

LOAD_BALANCE_LABELS = {
    "BALANCED": "מאוזן",
    "AEROBIC_LOW_SHORTAGE": "חסרים אימונים אירוביים קלים",
    "AEROBIC_HIGH_SHORTAGE": "חסרים אימונים אירוביים בעצימות גבוהה",
    "ANAEROBIC_SHORTAGE": "חסרים אימונים אנאירוביים",
    "AEROBIC_LOW_EXCESS": "עודף אימונים אירוביים קלים",
    "AEROBIC_HIGH_EXCESS": "עודף אימונים אירוביים בעצימות גבוהה",
    "ANAEROBIC_EXCESS": "עודף אימונים אנאירוביים",
    "NO_STATUS": "אין נתון",
}


def _label_for(phrase: Optional[str], labels: dict) -> Optional[str]:
    """
    Garmin suffixes several of these constants with a severity number -
    RECOVERY_1, RECOVERY_2, MAINTAINING_2 - which carries no meaning worth
    showing a user but does mean an exact-match lookup misses. Strip a
    trailing _<digits> before looking up, and fall through to the raw
    constant when nothing matches, so an unmapped phrase is visible as
    something to add rather than silently dropped.
    """
    if not phrase:
        return None
    base = re.sub(r"_\d+$", "", phrase)
    return labels.get(base, labels.get(phrase, phrase))


def _humanize_duration(minutes: int) -> str:
    """
    A forward-looking duration ("rest for this long"), rounded to the nearest
    hour rather than floored. Flooring turned 174 minutes into "2 שעות" and
    lost nearly an hour of the advice.
    """
    if minutes < 60:
        return f"{minutes} דקות"
    # Hours up to 48, matching _humanize_age above and for the same reason:
    # a 35-hour recovery rendered as "יום" hides ten hours of it, and this
    # number is advice the user acts on.
    if minutes < 48 * 60:
        hours = round(minutes / 60)
        if hours == 1:
            return "שעה"
        if hours == 2:
            return "שעתיים"
        return f"{hours} שעות"
    days = round(minutes / (24 * 60))
    if days == 2:
        return "יומיים"
    return f"{days} ימים"


def _format_race_time(seconds: int) -> str:
    """48:47 for anything under an hour, 1:50:47 above it."""
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


RACE_LABELS = [
    ("race_predict_5k_seconds", "5 ק\"מ"),
    ("race_predict_10k_seconds", "10 ק\"מ"),
    ("race_predict_half_seconds", "חצי מרתון"),
    ("race_predict_marathon_seconds", "מרתון"),
]

# How far back to look for a figure to compare today's prediction against.
# A month is long enough for training to have moved it and short enough that
# the comparison still describes the current block.
RACE_TREND_DAYS = 30


def format_race_predictions(session: Session, user_id: int) -> str:
    """
    Garmin's predicted finish times, with how each has moved.

    The movement is the point. A single predicted time is a number; the same
    number a minute slower than a month ago is evidence, and it is the only
    progress measure here that responds to training rather than to a single
    day's sleep.
    """
    metrics = _recent_metrics(session, user_id, days=RACE_TREND_DAYS + 7)
    if not metrics:
        return NO_DATA

    lines = [_rtl("🏁 *תחזיות זמנים*"), ""]
    found = False

    for field, label in RACE_LABELS:
        current, current_date = _latest_value(metrics, field)
        if current is None:
            continue
        found = True

        # Compared against a reading about a month old, not the immediately
        # preceding one: these move by seconds a day, so yesterday tells you
        # nothing.
        older = [m for m in metrics if m.date <= current_date - timedelta(days=RACE_TREND_DAYS)]
        past, past_date = _latest_value(older, field)

        note = ""
        if past is not None and past != current:
            delta = int(past) - int(current)
            # Faster is a smaller number, so a positive delta is an improvement.
            sign = "⬆️ מהר יותר ב" if delta > 0 else "⬇️ איטי יותר ב"
            note = f"  ·  {sign}-{_format_race_time(abs(delta))} מלפני חודש"

        lines.append(_rtl(f"{label} — *{_format_race_time(current)}*{note}"))

    if not found:
        return NO_DATA

    lines += ["", _rtl("_הערכה של גרמין לפי הכושר הנוכחי, לא תוצאה שנמדדה._")]
    return "\n".join(lines)


def _training_load_lines(metrics: list[DailyMetric]) -> list[str]:
    """
    Acute against chronic load, with the comparison spelled out.

    The two numbers alone mean nothing to a reader - 112 is only meaningful
    next to 219. Stating the direction is the entire value of showing them.
    """
    lines: list[str] = []

    acute, _ = _latest_value(metrics, "training_load_acute")
    chronic, _ = _latest_value(metrics, "training_load_chronic")
    if acute is not None and chronic:
        ratio = acute / chronic
        if ratio < 0.8:
            verdict = "מתחת לרגיל"
        elif ratio > 1.3:
            verdict = "מעל הרגיל"
        else:
            verdict = "בטווח הרגיל"
        lines.append(_rtl(f"📈 השבוע — *{acute}* מול בסיס *{chronic}* · {verdict}"))

    status, _ = _latest_value(metrics, "training_status")
    status_label = _label_for(status, TRAINING_STATUS_LABELS)
    if status_label:
        lines.append(_rtl(f"🎯 מצב אימון — *{status_label}*"))

    balance, _ = _latest_value(metrics, "load_balance")
    balance_label = _label_for(balance, LOAD_BALANCE_LABELS)
    if balance_label:
        lines.append(_rtl(f"⚖️ איזון עומסים — *{balance_label}*"))

    score, _ = _latest_value(metrics, "training_readiness_score")
    if score is not None:
        level, _ = _latest_value(metrics, "training_readiness_level")
        label = f" · {_label_for(level, READINESS_LABELS)}" if level else ""
        lines.append(_rtl(f"⚡ מוכנות לאימון — *{score}/100*{label}"))

    recovery, _ = _latest_value(metrics, "recovery_time_minutes")
    if recovery:
        lines.append(_rtl(f"🛌 זמן התאוששות מומלץ — *{_humanize_duration(recovery)}*"))

    return lines


FAMILY_NAMES = {
    "running": "ריצה",
    "cycling": "רכיבה",
    "swimming": "שחייה",
    "strength": "כוח",
    "walking": "הליכה",
    "hiking": "טיול",
    "yoga": "יוגה",
    "hiit": "HIIT",
    "mobility": "מוביליטי",
    "cardio": "קרדיו",
}


def workout_breakdown(activities) -> str:
    """
    '3 אימוני ריצה, אימון שחייה אחד' - most frequent first, grouped the way
    people talk about their week (a treadmill run is a run).
    """
    # Imported here: schedule reads workouts and plans, and only this needs it.
    from app.services.activity_view import type_label
    from app.services.schedule import activity_family

    counts: dict[str, int] = {}
    for activity in activities:
        family = activity_family(activity.activity_type) or "other"
        counts[family] = counts.get(family, 0) + 1
    parts = []
    for family, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        name = FAMILY_NAMES.get(family) or type_label(family).split(" ", 1)[-1]
        parts.append(f"אימון {name} אחד" if count == 1 else f"{count} אימוני {name}")
    return ", ".join(parts)


def format_week(session: Session, user_id: int) -> str:
    """Seven-day rollup - the view that answers 'how has my week actually been'."""
    metrics = _recent_metrics(session, user_id, days=7)
    if not metrics:
        return NO_DATA

    since = clock.today() - timedelta(days=7)
    activities = list(
        session.exec(
            select(Activity).where(Activity.user_id == user_id, Activity.start_time >= since)
        ).all()
    )

    lines = [_rtl("📈 *סיכום שבועי · 7 הימים האחרונים*"), ""]

    total_steps = sum(m.steps for m in metrics if m.steps is not None)
    if total_steps:
        lines.append(_rtl(f"👟 סה\"כ צעדים — *{total_steps:,}*"))
        lines.append(_rtl(f"_ממוצע {total_steps // len(metrics):,} ביום_"))

    avg_sleep = _average(metrics, "sleep_duration_minutes")
    if avg_sleep:
        lines.append("")
        lines.append(_rtl(f"😴 שינה ממוצעת — *{_format_minutes(int(avg_sleep))}*"))

    avg_rhr = _average(metrics, "resting_heart_rate")
    if avg_rhr:
        lines.append(_rtl(f"❤️ דופק מנוחה ממוצע — *{avg_rhr:.0f}*"))

    lines.append("")
    if activities:
        total_distance = sum(a.distance_meters or 0 for a in activities)
        total_minutes = sum((a.duration_seconds or 0) // 60 for a in activities)
        lines.append(_rtl(f"🏃 סה\"כ *{len(activities)}* אימונים: {workout_breakdown(activities)}"))
        if total_minutes:
            lines.append(_rtl(f"⏱ סה\"כ זמן — *{int(total_minutes)}* דקות"))
        if total_distance > 100:
            lines.append(_rtl(f'📏 סה"כ מרחק — *{total_distance / 1000:.1f}* ק"מ'))
    else:
        lines.append(_rtl("🏃 אימונים — *0*"))
        lines.append(_rtl("_שבוע של מנוחה. מה דעתך על אימון קל מחר?_"))

    return "\n".join(lines)


def format_metrics_snapshot(session: Session, user_id: int) -> str:
    metrics = _recent_metrics(session, user_id)
    if not metrics:
        return "אין עדיין נתונים מסונכרנים 🤔\nנסה ללחוץ על 🔄 סנכרון עכשיו."

    today = metrics[0]
    slow_metrics = _recent_metrics(session, user_id, days=SLOW_METRIC_LOOKBACK_DAYS)

    lines: list[str] = [
        _rtl(f"📊 *המדדים שלך* · {today.date.strftime('%d/%m')}"),
    ]

    # --- Sleep ---------------------------------------------------------
    sleep_minutes, sleep_date = _latest_value(metrics, "sleep_duration_minutes")
    if sleep_minutes is not None:
        latest_sleep = next(m for m in metrics if m.date == sleep_date)
        lines.append("")
        lines.append(_rtl("😴 *שינה*"))
        lines.append(_rtl(f"{_format_minutes(sleep_minutes)}{_date_note(sleep_date, today.date)}"))
        stages = []
        if latest_sleep.deep_sleep_minutes is not None:
            stages.append(f"עמוקה {latest_sleep.deep_sleep_minutes}")
        if latest_sleep.rem_sleep_minutes is not None:
            stages.append(f"REM {latest_sleep.rem_sleep_minutes}")
        if latest_sleep.light_sleep_minutes is not None:
            stages.append(f"קלה {latest_sleep.light_sleep_minutes}")
        if stages:
            lines.append(_rtl(f"_{' · '.join(stages)} דקות_"))

    # --- Heart & fitness -----------------------------------------------
    heart_lines: list[str] = []

    resting_hr, hr_date = _latest_value(metrics, "resting_heart_rate")
    if resting_hr is not None:
        heart_lines.append(_rtl(f"❤️ דופק מנוחה — *{resting_hr}*{_date_note(hr_date, today.date)}"))

    hrv, hrv_date = _latest_value(metrics, "avg_hrv")
    if hrv is not None:
        status, _ = _latest_value(metrics, "hrv_status")
        status_text = f" · {HRV_STATUS_LABELS.get(status, status)}" if status else ""
        heart_lines.append(_rtl(f"💓 HRV — *{hrv}*{status_text}{_date_note(hrv_date, today.date)}"))

    vo2, vo2_date = _latest_value(slow_metrics, "vo2_max")
    if vo2 is not None:
        heart_lines.append(_rtl(f"🫁 VO₂ max — *{vo2:.1f}*{_date_note(vo2_date, today.date)}"))

    fitness_age, fitness_age_date = _latest_value(slow_metrics, "fitness_age")
    if fitness_age is not None:
        heart_lines.append(_rtl(f"🎂 גיל כושר — *{fitness_age}*{_date_note(fitness_age_date, today.date)}"))

    if heart_lines:
        lines.append("")
        lines.append(_rtl("*לב וכושר*"))
        lines.extend(heart_lines)

    # --- Recovery -------------------------------------------------------
    recovery_lines: list[str] = []

    body_battery, bb_date = _latest_value(metrics, "body_battery_high")
    if body_battery is not None:
        low, _ = _latest_value(metrics, "body_battery_low")
        # Range written low-to-high so the numbers read naturally inside an
        # RTL line, instead of "peak X (low Y)" which the bidi algorithm
        # was visually reversing.
        value = f"{low}–{body_battery}" if low is not None else f"{body_battery}"
        recovery_lines.append(_rtl(f"🔋 Body Battery — *{value}*{_date_note(bb_date, today.date)}"))

    stress, stress_date = _latest_value(metrics, "avg_stress_level")
    if stress is not None:
        recovery_lines.append(_rtl(f"😰 סטרס ממוצע — *{stress}*{_date_note(stress_date, today.date)}"))

    if recovery_lines:
        lines.append("")
        lines.append(_rtl("*התאוששות*"))
        lines.extend(recovery_lines)

    # --- Today's activity ----------------------------------------------
    activity_lines: list[str] = []
    if today.steps is not None:
        activity_lines.append(_rtl(f"👟 צעדים — *{today.steps:,}*"))
    if today.active_calories is not None:
        activity_lines.append(_rtl(f"🔥 קלוריות פעילות — *{today.active_calories:,}*"))
    if today.distance_meters:
        activity_lines.append(_rtl(f'📏 מרחק — *{today.distance_meters / 1000:.2f}* ק"מ'))
    intensity = (today.moderate_intensity_minutes or 0) + (today.vigorous_intensity_minutes or 0)
    if intensity:
        activity_lines.append(_rtl(f"⚡ דקות עצימות — *{intensity}*"))

    if activity_lines:
        lines.append("")
        lines.append(_rtl("*הפעילות היום*"))
        lines.extend(activity_lines)

    return "\n".join(lines)


def format_recent_activities(session: Session, user_id: int, limit: int = 5) -> str:
    activities = list(
        session.exec(
            select(Activity)
            .where(Activity.user_id == user_id)
            .order_by(col(Activity.start_time).desc())
            .limit(limit)
        ).all()
    )

    if not activities:
        return "עדיין לא נמצאו אימונים מסונכרנים 🤔\nנסה ללחוץ על 🔄 סנכרון עכשיו."

    lines = [_rtl("🏃 *האימונים האחרונים שלך*")]
    for activity in activities:
        label = ACTIVITY_TYPE_LABELS.get(activity.activity_type or "", activity.activity_type or "אימון")
        lines.append("")
        lines.append(_rtl(f"*{label}* · {activity.start_time.strftime('%d/%m %H:%M')}"))

        details = []
        if activity.distance_meters:
            details.append(f'{activity.distance_meters / 1000:.2f} ק"מ')
        if activity.duration_seconds:
            details.append(watch_time(timer_seconds(activity)))
        pace = mm_ss(pace_seconds(activity))
        if pace:
            details.append(f'{pace} לק"מ')
        if activity.avg_heart_rate:
            details.append(f"דופק {int(activity.avg_heart_rate)}")
        if activity.calories:
            details.append(f"{int(activity.calories)} קל'")

        if details:
            lines.append(_rtl(f"_{' · '.join(details)}_"))

    return "\n".join(lines)


def format_status(session: Session, user: User) -> str:
    """Account/settings overview - what's linked, when it last synced, summary time."""
    from app.models.garmin_account import GarminAccount

    account = session.exec(select(GarminAccount).where(GarminAccount.user_id == user.id)).first()

    lines = [_rtl("⚙️ *ההגדרות שלך*"), ""]
    if account is None:
        lines.append(_rtl("🔗 גרמין — *לא מחובר*"))
    else:
        lines.append(_rtl("🔗 גרמין — *מחובר* ✅"))
        if account.last_sync_at:
            lines.append(_rtl(f"🔄 סנכרון אחרון — {clock.utc_to_local(account.last_sync_at).strftime('%d/%m %H:%M')}"))
        if account.last_sync_error:
            lines.append(_rtl("⚠️ הסנכרון האחרון נכשל - נסה שוב מאוחר יותר"))

    if user.daily_summary_hour is None:
        lines.append(_rtl("🔔 סיכום יומי — *כבוי*"))
    else:
        lines.append(_rtl(f"🔔 סיכום יומי — כל יום ב-*{user.daily_summary_hour:02d}:00*"))

    if user.training_goal:
        lines.append(_rtl(f"🎯 מטרה — {user.training_goal}"))

    lines.append("")
    lines.append(_rtl("_סנכרון אוטומטי רץ פעמיים ביום, ב-08:00 וב-20:00_"))
    return "\n".join(lines)
