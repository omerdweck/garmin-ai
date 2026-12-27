"""
"Am I ready to train today?" as computed numbers, before any model sees them.

The coach used to get fourteen raw rows and work out averages, trends and
debts in its head - which a language model does unreliably, and differently
each time it is asked. Here the arithmetic is done once, in Python, and the
coach, the daily summary, the bot and the app all read the same snapshot:
the app's card and the coach's answer can no longer disagree about the day.

Two layers, like anomaly_rules/anomalies:
    assess()   - pure: numbers in, a snapshot out. No database, no clock.
    snapshot() - loads one athlete's numbers and calls assess().

What goes in:
    load   - Fitness/Fatigue/Form from workout_stats (Garmin's per-workout
             load; an effort-based estimate for manual workouts), and the
             ramp: how much Fitness rose over the last 7 days.
    hrv    - the 7-day average against the athlete's own 28-day baseline.
    rhr    - the latest resting HR against the same kind of baseline.
    sleep  - debt over 7 nights against the athlete's own sleep target.
    garmin - Garmin's readiness score, which weighs sleep, recovery time,
             HRV, load and stress. When there is one for today it decides
             the verdict, and our numbers above explain it. Without one (no
             sync yet, a watch that has no such score) our numbers decide.
             Body Battery is context only.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from sqlmodel import Session, select

from app.core.config import settings
from app.models.daily_metric import DailyMetric
from app.models.metric_alert import MetricBaseline
from app.models.user import User
from app.services.gender import of as gender_of
from app.services.gender import word

DEFAULT_SLEEP_TARGET_MINUTES = 8 * 60
MIN_SLEEP_TARGET_MINUTES = 5 * 60
MAX_SLEEP_TARGET_MINUTES = 11 * 60
# Offered as choices in the bot and on the website: half-hour steps.
SLEEP_TARGET_CHOICES = list(range(6 * 60, 9 * 60 + 1, 30))

WINDOW_DAYS = 7
# HRV needs a few nights before a weekly average means anything.
MIN_HRV_NIGHTS = 3
# A resting HR older than this says nothing about today.
RHR_MAX_AGE_DAYS = 2
# Five hours short over a week - most of a night lost.
SLEEP_DEBT_FLAG_MINUTES = 5 * 60
# Last night this far under target counts on its own.
SHORT_NIGHT_MARGIN_MINUTES = 60 + 30
# Fitness rising faster than this in a week is the classic injury pattern:
# more than 10% of where it stood, and at least a few points so that a
# beginner going from 3 to 5 is not "ramping dangerously".
RAMP_FLAG_PCT = 10.0
RAMP_FLAG_MIN_POINTS = 5.0

# Form zones. The app's gauge draws the same edges (LoadBalance.tsx).
LOAD_ZONE_TEXT = {
    # zone: (the state in a word, what to do about it)
    "high": ("עומס גבוה", "כדאי יום קל או מנוחה"),
    "building": ("בונה כושר", "עומס פרודוקטיבי, אפשר להמשיך כמתוכנן"),
    "balanced": ("מאוזן", "אפשר להעמיס היום"),
    "fresh": ("רענן", "אפשר להעמיס היום, יום טוב לאימון קשה"),
}

# Flags that come from the body (or from a load deep in the red) weigh more
# than the ones that are early warnings.
MAJOR_FLAGS = {"load_high", "hrv_low", "rhr_high"}

VERDICTS = {
    # level: (emoji, title as {masculine|feminine|neutral}, what to do)
    "push": ("🟢", "{מוכן|מוכנה|הגוף מוכן} לאימון איכותי", "יום טוב לאימון קשה"),
    "normal": ("🟢", "{מוכן|מוכנה|הגוף מוכן} לאימון כרגיל", "אפשר להתאמן כמתוכנן"),
    "easy": ("🟡", "עדיף יום קל", "אימון קל או קצר יותר מהמתוכנן"),
    "rest": ("🔴", "הגוף מבקש מנוחה", "מנוחה או תנועה קלה בלבד"),
}


# Garmin's own edges: 1-24 poor, 25-49 low, 50-74 moderate, 75-94 high, 95+ prime.
GARMIN_LEVELS = ((25, "rest"), (50, "easy"), (75, "normal"))


def garmin_level(score: float) -> str:
    return next((level for edge, level in GARMIN_LEVELS if score < edge), "push")


def load_zone(form: float) -> str:
    if form < -30:
        return "high"
    if form < -10:
        return "building"
    if form <= 5:
        return "balanced"
    return "fresh"


@dataclass(frozen=True)
class BaselineIn:
    mean: float
    std: float


def _hours(minutes: float) -> str:
    h, m = divmod(int(round(minutes)), 60)
    return f"{h}:{m:02d}"


def _window(series: dict[date, float], today: date, days: int) -> list[tuple[date, float]]:
    start = today - timedelta(days=days - 1)
    return sorted((d, v) for d, v in series.items() if start <= d <= today and v is not None)


def _load(fitness_series: list[tuple[float, float, float]], estimated_share: Optional[float]) -> Optional[dict]:
    """fitness_series: (fitness, fatigue, form) per consecutive day, ending today."""
    if not fitness_series:
        return None
    fitness, fatigue, form = fitness_series[-1]
    ramp = None
    if len(fitness_series) > WINDOW_DAYS:
        ramp = fitness - fitness_series[-1 - WINDOW_DAYS][0]
    zone = load_zone(form)
    return {
        "fitness": round(fitness, 1),
        "fatigue": round(fatigue, 1),
        "form": round(form, 1),
        "zone": zone,
        "zone_word": LOAD_ZONE_TEXT[zone][0],
        "ramp_7d": None if ramp is None else round(ramp, 1),
        "ramp_base": None if ramp is None else round(fitness - ramp, 1),
        # Share of the last week's load that is our estimate for manual
        # workouts rather than Garmin's measurement.
        "estimated_share_7d": None if estimated_share is None else round(estimated_share, 2),
    }


def _hrv(series: dict[date, float], today: date, base: Optional[BaselineIn], std_factor: float) -> Optional[dict]:
    nights = _window(series, today, WINDOW_DAYS)
    if len(nights) < MIN_HRV_NIGHTS or base is None or base.mean <= 0:
        return None
    avg = sum(v for _, v in nights) / len(nights)
    if avg < base.mean - std_factor * base.std:
        status = "low"
    elif avg > base.mean + std_factor * base.std:
        status = "high"
    else:
        status = "normal"
    return {
        "avg_7d": round(avg, 1),
        "baseline": round(base.mean, 1),
        "diff_pct": round((avg - base.mean) / base.mean * 100, 1),
        "status": status,
        "nights": len(nights),
    }


def _rhr(series: dict[date, float], today: date, base: Optional[BaselineIn], delta_limit: int) -> Optional[dict]:
    recent = _window(series, today, RHR_MAX_AGE_DAYS)
    if not recent or base is None:
        return None
    day, last = recent[-1]
    delta = last - base.mean
    return {
        "last": round(last),
        "on": day.isoformat(),
        "baseline": round(base.mean, 1),
        "delta": round(delta, 1),
        "status": "high" if delta >= delta_limit else "normal",
    }


def _sleep(series: dict[date, float], today: date, target: int) -> Optional[dict]:
    nights = _window(series, today, WINDOW_DAYS)
    if not nights:
        return None
    last_night = series.get(today)
    return {
        "target_minutes": target,
        # Sleep is stored on the day it ended, so today's row is last night.
        "last_night_minutes": None if last_night is None else round(last_night),
        "debt_minutes_7d": round(sum(max(0.0, target - v) for _, v in nights)),
        "avg_minutes_7d": round(sum(v for _, v in nights) / len(nights)),
        "nights": len(nights),
    }


def _flags(load, hrv, rhr, sleep) -> tuple[list[dict], list[dict]]:
    """(what argues for holding back, what argues it is fine) - each a code and a Hebrew line."""
    flags, positives = [], []

    if load:
        if load["zone"] == "high":
            flags.append({"code": "load_high", "text": f"העומס המצטבר גבוה (רעננות {load['form']:+.0f})"})
        elif load["zone"] == "fresh":
            positives.append({"code": "fresh", "text": f"הגוף רענן (רעננות {load['form']:+.0f})"})
        ramp, base = load["ramp_7d"], load["ramp_base"]
        if ramp is not None and ramp >= RAMP_FLAG_MIN_POINTS and ramp > (base or 0) * RAMP_FLAG_PCT / 100:
            flags.append({"code": "ramp_fast", "text": f"הכושר עלה מהר השבוע (+{ramp:.0f}), כדאי להיזהר מעומס יתר"})

    if hrv:
        if hrv["status"] == "low":
            flags.append({"code": "hrv_low", "text": f"ה־HRV בשבוע האחרון נמוך ב־{abs(hrv['diff_pct']):.0f}% מהרגיל שלך"})
        else:
            positives.append({"code": "hrv_ok", "text": "ה־HRV בטווח הרגיל שלך"})

    if rhr and rhr["status"] == "high":
        flags.append({"code": "rhr_high", "text": f"הדופק במנוחה גבוה ב־{rhr['delta']:.0f} פעימות מהרגיל"})

    if sleep:
        if sleep["debt_minutes_7d"] >= SLEEP_DEBT_FLAG_MINUTES:
            flags.append({"code": "sleep_debt", "text": f"חוב שינה של {_hours(sleep['debt_minutes_7d'])} שעות בשבוע האחרון"})
        last = sleep["last_night_minutes"]
        if last is not None and last < sleep["target_minutes"] - SHORT_NIGHT_MARGIN_MINUTES:
            flags.append({"code": "short_night", "text": f"ישנת הלילה {_hours(last)}, פחות מהיעד שלך"})
        elif last is not None and last >= sleep["target_minutes"]:
            positives.append({"code": "slept_well", "text": f"ישנת הלילה {_hours(last)}"})

    return flags, positives


def _verdict(flags: list[dict], load: Optional[dict]) -> str:
    codes = {f["code"] for f in flags}
    major = len(codes & MAJOR_FLAGS)
    minor = len(codes - MAJOR_FLAGS)
    if major >= 2 or (major == 1 and minor >= 2):
        return "rest"
    if major == 1 or minor >= 2:
        return "easy"
    if minor == 0 and load and load["zone"] == "fresh":
        return "push"
    return "normal"


def assess(
    *,
    today: date,
    fitness_series: list[tuple[float, float, float]],
    estimated_share: Optional[float],
    hrv: dict[date, float],
    rhr: dict[date, float],
    sleep: dict[date, float],
    hrv_base: Optional[BaselineIn],
    rhr_base: Optional[BaselineIn],
    sleep_target: int,
    garmin: dict,
    hrv_std_factor: float,
    rhr_delta: int,
    gender: Optional[str] = None,
) -> dict:
    load = _load(fitness_series, estimated_share)
    hrv_part = _hrv(hrv, today, hrv_base, hrv_std_factor)
    rhr_part = _rhr(rhr, today, rhr_base, rhr_delta)
    sleep_part = _sleep(sleep, today, sleep_target)
    flags, positives = _flags(load, hrv_part, rhr_part, sleep_part)

    verdict = None
    score = garmin.get("readiness_score")
    # Without load, HRV or sleep there is nothing to judge a day on - a
    # resting HR alone is not a verdict.
    if score is not None or load or hrv_part or sleep_part:
        level = _verdict(flags, load) if score is None else garmin_level(score)
        if score is not None and level in ("rest", "easy"):
            flags.insert(0, {"code": "garmin_readiness", "text": f"ציון המוכנות של Garmin נמוך ({score:.0f} מתוך 100)"})
        emoji, title, advice = VERDICTS[level]
        verdict = {"level": level, "emoji": emoji, "title": word(title, gender), "advice": advice,
                   "source": "ours" if score is None else "garmin"}

    return {
        "date": today.isoformat(),
        "verdict": verdict,
        "flags": flags,
        "positives": positives,
        "load": load,
        "hrv": hrv_part,
        "rhr": rhr_part,
        "sleep": sleep_part,
        "garmin": {k: v for k, v in garmin.items() if v is not None},
    }


# --- loading ---------------------------------------------------------------

def sleep_target(session: Session, user_id: int) -> int:
    # One column, not the row: the website's database role may read only
    # the preference columns of "user".
    value = session.exec(select(User.sleep_target_minutes).where(User.id == user_id)).first()
    return value or DEFAULT_SLEEP_TARGET_MINUTES


def snapshot(session: Session, user_id: int, today: date) -> dict:
    """Today's readiness for one athlete. Reads only; safe for the read-only web role."""
    from app.services import workout_stats

    first, daily_load = workout_stats._daily_load(session, user_id, today)
    fitness_series: list[tuple[float, float, float]] = []
    estimated_share = None
    if first is not None and first <= today:
        days = [first + timedelta(days=i) for i in range((today - first).days + 1)]
        fitness_series = workout_stats.fitness_fatigue([daily_load.get(d, 0.0) for d in days])
        week = workout_stats._rows(session, user_id, today - timedelta(days=WINDOW_DAYS - 1), today)
        total = sum(r.load for r in week)
        if total > 0:
            estimated_share = sum(r.load for r in week if r.estimated) / total

    rows = session.exec(
        select(DailyMetric).where(
            DailyMetric.user_id == user_id,
            DailyMetric.date >= today - timedelta(days=WINDOW_DAYS - 1),
            DailyMetric.date <= today,
        )
    ).all()
    by_day = {r.date: r for r in rows}

    def series(column: str) -> dict[date, float]:
        return {d: getattr(r, column) for d, r in by_day.items() if getattr(r, column) is not None}

    baselines = {
        b.metric: BaselineIn(b.mean, b.std)
        for b in session.exec(select(MetricBaseline).where(MetricBaseline.user_id == user_id)).all()
    }
    latest = by_day.get(today)

    return assess(
        today=today,
        fitness_series=fitness_series,
        estimated_share=estimated_share,
        hrv=series("avg_hrv"),
        rhr=series("resting_heart_rate"),
        sleep=series("sleep_duration_minutes"),
        hrv_base=baselines.get("avg_hrv"),
        rhr_base=baselines.get("resting_heart_rate"),
        sleep_target=sleep_target(session, user_id),
        garmin={
            "readiness_score": latest.training_readiness_score if latest else None,
            "readiness_level": latest.training_readiness_level if latest else None,
            "body_battery_high": latest.body_battery_high if latest else None,
        },
        hrv_std_factor=settings.anomaly_hrv_std_factor,
        rhr_delta=settings.anomaly_rhr_delta,
        gender=gender_of(session, user_id),
    )


# --- the app's card ------------------------------------------------------------

def card(snap: dict) -> Optional[dict]:
    """
    The snapshot cut down to what the Today screen shows: the verdict, why,
    and one row each for load, HRV and sleep. Built here rather than in the
    frontend so the words match the coach's - the coach reads the same
    snapshot. A row whose data is missing is left out, not shown empty.
    """
    verdict = snap.get("verdict")
    if verdict is None:
        return None

    rows = []
    load = snap.get("load")
    if load:
        rows.append({
            "key": "load",
            "label": "עומס",
            "value": load["zone_word"],
            "note": f"רעננות {load['form']:+.0f} · כושר {load['fitness']:.0f} · עייפות {load['fatigue']:.0f}",
            "bad": load["zone"] == "high",
        })
    hrv = snap.get("hrv")
    if hrv:
        diff = abs(hrv["diff_pct"])
        note = {
            "low": f"נמוך ב־{diff:.0f}% מהרגיל שלך ({hrv['baseline']:.0f})",
            "high": f"גבוה ב־{diff:.0f}% מהרגיל שלך ({hrv['baseline']:.0f})",
        }.get(hrv["status"], f"בטווח הרגיל שלך ({hrv['baseline']:.0f})")
        rows.append({
            "key": "hrv",
            "label": "HRV",
            "value": f"{hrv['avg_7d']:.0f} ממוצע שבועי",
            "note": note,
            "bad": hrv["status"] == "low",
        })
    sleep = snap.get("sleep")
    if sleep:
        debt = sleep["debt_minutes_7d"]
        rows.append({
            "key": "sleep",
            "label": "שינה",
            "value": f"חוב של {_hours(debt)} שעות" if debt else "בלי חוב שינה",
            "note": f"ב־{sleep['nights']} הלילות האחרונים, מול יעד של {_hours(sleep['target_minutes'])}",
            "bad": debt >= SLEEP_DEBT_FLAG_MINUTES,
        })

    share = (load or {}).get("estimated_share_7d") or 0
    return {
        "level": verdict["level"],
        "emoji": verdict["emoji"],
        "title": verdict["title"],
        "advice": verdict["advice"],
        "source": verdict["source"],
        "reasons": [f["text"] for f in snap.get("flags", [])][:3],
        "rows": rows,
        # Most of the week's load is our estimate for manual workouts.
        "estimated": share >= 0.5,
    }
