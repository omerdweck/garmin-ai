"""
The one place that opens a Redis connection, so the password (and anything
else the connection needs) can't be forgotten in one of the callers. Celery
builds its own from settings.redis_url.
"""

import redis

from app.core.config import settings


def connect(**options) -> redis.Redis:
    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password or None,
        **options,
    )
