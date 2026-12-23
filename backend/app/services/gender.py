"""
Whether to address a member in the masculine, the feminine, or neither.

Garmin's profile answers it (read once by the sync); the settings page can
correct it. It decides wording, pictures and the muscle figure, and the coach
is told so it addresses the member properly. It never changes how hard a
workout is: that comes from the member's own numbers.
"""

import re
from typing import Optional

from sqlmodel import Session, select

from app.models.user import User

MALE, FEMALE = "male", "female"
UNSPECIFIED = "unspecified"  # Garmin was asked and had nothing usable
NEUTRAL = "none"  # the member asked for no preference
CHOICES = (MALE, FEMALE, NEUTRAL)


def effective(garmin: Optional[str], choice: Optional[str]) -> Optional[str]:
    """'male', 'female' or None. The member's own choice beats Garmin's value."""
    value = choice or garmin
    return value if value in (MALE, FEMALE) else None


def of(session: Session, user_id: int) -> Optional[str]:
    # Columns, not the row: the public database roles may read only these.
    row = session.exec(select(User.gender_garmin, User.gender_choice).where(User.id == user_id)).first()
    return effective(row.gender_garmin, row.gender_choice) if row else None


def from_garmin(profile: Optional[dict]) -> str:
    """Garmin's user settings -> what is stored. Never raises, never guesses."""
    data = (profile or {}).get("userData") if isinstance(profile, dict) else None
    value = data.get("gender") if isinstance(data, dict) else None
    value = value.strip().lower() if isinstance(value, str) else ""
    return value if value in (MALE, FEMALE) else UNSPECIFIED


_FORMS = re.compile(r"\{([^{}|]*)\|([^{}|]*)\|([^{}|]*)\}")


def word(text: str, gender: Optional[str]) -> str:
    """Fills '{masculine|feminine|neutral}' in a sentence. All three forms are required."""
    index = {MALE: 1, FEMALE: 2}.get(gender, 3)
    return _FORMS.sub(lambda m: m.group(index), text)


def coach_line(gender: Optional[str]) -> str:
    """One line for the coach's context."""
    how = {
        MALE: "Address this athlete in Hebrew masculine forms (male, per their profile).",
        FEMALE: "Address this athlete in Hebrew feminine forms (female, per their profile).",
    }.get(gender, "This athlete's gender is unknown: prefer gender-neutral Hebrew phrasing.")
    return (
        how + " Never make a workout easier or harder because of gender alone: "
        "intensity comes from their own numbers."
    )
