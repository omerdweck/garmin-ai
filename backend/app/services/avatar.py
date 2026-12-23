"""
The member's profile picture and initials.

Runs in the public API process as web_rw, whose rights cover this one table.
The picture is only ever returned to its owner, as a data: URL - there is no
address another member could guess. The type is read from the bytes, never
from what the browser claimed, so nothing but a picture can be stored.
"""

import base64
import binascii
import re
from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session

from app.models.user_avatar import UserAvatar

MAX_BYTES = 200_000  # the page sends 256x256, normally 10-30 KB
INITIALS = re.compile(r"[A-Za-z]{1,3}")


class AvatarError(ValueError):
    """A refusal in words for the member."""


def image_type(data: bytes) -> Optional[str]:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def read(session: Session, user_id: int) -> dict:
    row = session.get(UserAvatar, user_id)
    photo = None
    if row is not None and row.image:
        photo = f"data:{image_type(row.image)};base64,{base64.b64encode(row.image).decode('ascii')}"
    return {"photo": photo, "initials": row.initials if row else None}


def save(session: Session, user_id: int, changes: dict) -> dict:
    """`photo` (base64, or None to remove it) and `initials`: only the keys given change."""
    row = session.get(UserAvatar, user_id) or UserAvatar(user_id=user_id)
    if "photo" in changes:
        row.image = _decode(changes["photo"]) if changes["photo"] else None
    if "initials" in changes:
        wanted = (changes["initials"] or "").strip()
        if wanted and not INITIALS.fullmatch(wanted):
            raise AvatarError("ראשי התיבות הם עד שלוש אותיות באנגלית.")
        row.initials = wanted.upper() or None
    row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    session.commit()
    return read(session, user_id)


def _decode(photo: str) -> bytes:
    try:
        data = base64.b64decode(photo, validate=True)
    except (binascii.Error, ValueError):
        raise AvatarError("הקובץ הזה אינו תמונה.")
    if len(data) > MAX_BYTES:
        raise AvatarError("התמונה גדולה מדי.")
    if image_type(data) is None:
        raise AvatarError("הקובץ הזה אינו תמונה.")
    return data
