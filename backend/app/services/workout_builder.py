"""
The workout builder's rules, shared by the bot and the website: which
sports, by time or distance, the sensible ranges, the focus options, and
the request the coach receives - in plain words, as if the athlete typed it.
"""

from datetime import date
from typing import Optional

from app.models.plan_session import DAY_NAMES_HE, week_index
from app.services.workout_view import SPORT_LABELS

BUILDER_SPORTS = ["running", "cycling", "swimming", "strength", "walking", "hiit", "yoga", "mobility"]
DURATIONS = [20, 30, 45, 60, 90]
# Sports a workout can be built by distance for. The athlete types the
# distance itself ("5.5") - any number, not a list of presets. It travels
# in metres, so 5.5 km is 5500 and callback data never needs a decimal point.
DISTANCE_SPORTS = {"running", "walking", "swimming", "cycling"}
# What a typed amount may be. Outside these it is a typo, not a workout.
TIME_RANGE_MINUTES = (5, 300)
DISTANCE_RANGE_METRES = {
    "running": (1000, 50000),
    "walking": (1000, 40000),
    "swimming": (100, 10000),
    "cycling": (5000, 300000),
}
FOCUS = {
    "running": {"easy": "ריצה קלה", "intervals": "אינטרוולים", "tempo": "טמפו", "long": "ריצה ארוכה", "hills": "עליות"},
    "cycling": {"endurance": "סיבולת", "sweetspot": "סוויט-ספוט", "vo2": "VO2max", "recovery": "התאוששות"},
    "swimming": {"technique": "טכניקה", "endurance": "סיבולת", "speed": "מהירות"},
    "strength": {"full": "גוף מלא", "upper": "פלג גוף עליון", "lower": "רגליים", "core": "ליבה"},
    "walking": {"easy": "הליכה נינוחה", "brisk": "הליכה מהירה"},
    "hiit": {"general": "כללי"},
    "yoga": {"general": "כללי"},
    "mobility": {"general": "כללי"},
}


def amount_text(sport: str, mode: str, amount: int) -> str:
    if mode == "t":
        return f"{amount} דק'"
    if sport == "swimming":
        return f"{amount:,} מ'"
    return f"{amount / 1000:g} ק\"מ"


def builder_request(sport: str, mode: str, amount: int, focus: str, day: Optional[date] = None) -> str:
    """What the builder asks the coach - plain words, as if the athlete typed it."""
    label = SPORT_LABELS[sport][1]
    if mode == "t":
        size = f"של כ-{amount} דקות"
    elif sport == "swimming":
        size = f"של {amount:,} מטר בסך הכל"
    else:
        size = f"של {amount / 1000:g} ק\"מ בסך הכל"
    text = f"תבנה לי אימון {label} {size}, מיקוד: {FOCUS[sport][focus]}"
    if day:
        text += f", ליום {DAY_NAMES_HE[week_index(day)]} {day.strftime('%d.%m')}"
    text += ". תתאים אותו לנתונים ולתוכנית שלי, ותשמור אותו עם build_workout"
    if day:
        text += f" עם date={day.isoformat()}"
    return text + "."


def valid_amount(sport: str, mode: str, amount: int) -> bool:
    if mode == "t":
        return TIME_RANGE_MINUTES[0] <= amount <= TIME_RANGE_MINUTES[1]
    low, high = DISTANCE_RANGE_METRES.get(sport, (0, -1))
    return low <= amount <= high
