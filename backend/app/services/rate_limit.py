"""
How many times something may be tried, counted in Redis.

In Redis rather than in the process, for the same reason as the locks in
sync_lock.py: the count has to hold across every worker and survive a
restart, or an attacker just waits for the next deploy.

A fixed window: the first attempt starts a 15-minute clock, and the count
resets when it runs out. Cruder than a sliding window, but it needs one
INCR and one EXPIRE, and an attacker gains at most one extra window's worth
at the boundary - five more guesses, which changes nothing.
"""

import logging

from app.services.sync_lock import _redis

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 15 * 60


def hit(key: str, limit: int, window_seconds: int = WINDOW_SECONDS) -> bool:
    """
    Counts one attempt. True if it is within the limit, False if it is over.

    If Redis is down this answers True - the login is not refused. The
    alternative locks every user out whenever Redis restarts, and the
    password check still stands behind it; the failure is logged loudly.
    """
    full_key = f"ratelimit:{key}"
    try:
        client = _redis()
        count = client.incr(full_key)
        if count == 1:
            client.expire(full_key, window_seconds)
        return count <= limit
    except Exception:
        logger.exception("Rate limiter unavailable - allowing %s", key)
        return True


def clear(key: str) -> None:
    """After a successful login: the user's own earlier typos stop counting against them."""
    try:
        _redis().delete(f"ratelimit:{key}")
    except Exception:
        logger.exception("Rate limiter unavailable - could not clear %s", key)
