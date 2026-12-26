"""
How many times something may be tried, counted in Redis.

In Redis rather than in the process, for the same reason as the locks in
sync_lock.py: the count has to hold across every worker and survive a
restart, or an attacker just waits for the next deploy.

A fixed window: the first attempt starts a 15-minute clock, and the count
resets when it runs out. Cruder than a sliding window, but it needs one
INCR and one EXPIRE (sent as one transaction), and an attacker gains at most one extra window's worth
at the boundary - five more guesses, which changes nothing.
"""

import ipaddress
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
        # Both or neither: a crash between them would leave a count with no
        # expiry, and whoever it counts refused for ever. NX: only the first
        # attempt starts the clock.
        pipe = _redis().pipeline(transaction=True)
        pipe.incr(full_key)
        pipe.expire(full_key, window_seconds, nx=True)
        count, _ = pipe.execute()
        return count <= limit
    except Exception:
        logger.exception("Rate limiter unavailable - allowing %s", key)
        return True


def network(ip: str) -> str:
    """
    What to count for a visitor's address. An IPv6 connection comes with a
    whole /64 of addresses to pick from, so the /64 is the visitor; an IPv4
    address is itself.
    """
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 4:
        return ip
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network((address, 64), strict=False))


def clear(key: str) -> None:
    """After a successful login: the user's own earlier typos stop counting against them."""
    try:
        _redis().delete(f"ratelimit:{key}")
    except Exception:
        logger.exception("Rate limiter unavailable - could not clear %s", key)
