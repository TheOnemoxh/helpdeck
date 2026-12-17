"""Fixed-window rate limiting.

Redis (atomic INCR + EXPIRE) when a worker stack is available; a PostgreSQL upsert on
serverless hosts, where every function instance must share the same counters.
"""

import time

from fastapi import HTTPException, status
from sqlalchemy import text

from app.core.config import get_settings
from app.core.redis import get_redis

_UPSERT = text(
    """
    INSERT INTO rate_limit_counters (key, window_start, hits)
    VALUES (:key, :window, 1)
    ON CONFLICT (key, window_start) DO UPDATE SET hits = rate_limit_counters.hits + 1
    RETURNING hits
    """
)
_CLEANUP = text("DELETE FROM rate_limit_counters WHERE window_start < :before")


async def _count_redis(key: str, window: int, window_seconds: int) -> int:
    redis_key = f"rl:{key}:{window}"
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.incr(redis_key)
        pipe.expire(redis_key, window_seconds + 1)
        count, _ = await pipe.execute()
    return int(count)


async def _count_postgres(key: str, window: int) -> int:
    from app.db.session import get_sessionmaker

    # Its own short transaction, so the count survives even if the request later fails.
    async with get_sessionmaker()() as session, session.begin():
        hits = await session.scalar(_UPSERT, {"key": key, "window": window})
        if window % 10 == 0:
            await session.execute(_CLEANUP, {"before": window - 10})
    return int(hits or 0)


async def hit(key: str, limit: int, window_seconds: int = 60) -> None:
    window = int(time.time() // window_seconds)
    if get_settings().rate_limit_backend == "postgres":
        count = await _count_postgres(key, window)
    else:
        count = await _count_redis(key, window, window_seconds)
    if count > limit:
        retry_after = window_seconds - int(time.time()) % window_seconds
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
