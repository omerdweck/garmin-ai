"""
The coach's answer while it is being written, for the website.

The worker writes the answer and the page asks another process for it, so what
has been written so far waits in Redis, under the job's id. It is a preview
only: the finished answer arrives as the job's result and is stored in the
conversation, and nothing here can fail the turn.
"""

import logging
import time

from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

# Written this often at most; the page asks about twice a second.
WRITE_EVERY_SECONDS = 0.3
# If the worker dies, nobody else would remove it.
TTL_SECONDS = 5 * 60


def _key(job_id: str) -> str:
    return f"webchat:live:{job_id}"


class LiveAnswer:
    """Call it with all the text so far; an empty text takes back what was shown."""

    def __init__(self, job_id: str):
        self._key = _key(job_id)
        self._written_at = 0.0

    def __call__(self, text: str) -> None:
        now = time.monotonic()
        if text and now - self._written_at < WRITE_EVERY_SECONDS:
            return
        try:
            if text:
                _redis().set(self._key, text, ex=TTL_SECONDS)
                self._written_at = now
            else:
                _redis().delete(self._key)
                self._written_at = 0.0
        except Exception:
            logger.warning("Could not show an answer being written", exc_info=True)


def read(job_id: str) -> str:
    text = _redis().get(_key(job_id))
    return text.decode() if text else ""
