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


_PEEK = text("SELECT hits FROM rate_limit_counters WHERE key = :key AND window_start = :window")


async def _peek_postgres(key: str, window: int) -> int:
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as session:
        hits = await session.scalar(_PEEK, {"key": key, "window": window})
    return int(hits or 0)


async def _peek_redis(key: str, window: int) -> int:
    value = await get_redis().get(f"rl:{key}:{window}")
    return int(value or 0)


def _too_many(window_seconds: int) -> HTTPException:
    retry_after = window_seconds - int(time.time()) % window_seconds
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Rate limit exceeded",
        headers={"Retry-After": str(retry_after)},
    )


async def record(key: str, window_seconds: int = 60) -> int:
    """Counts one event in the current window and returns the new total."""
    window = int(time.time() // window_seconds)
    if get_settings().rate_limit_backend == "postgres":
        return await _count_postgres(key, window)
    return await _count_redis(key, window, window_seconds)


async def hit(key: str, limit: int, window_seconds: int = 60) -> None:
    """Counts one request and refuses it once the window holds more than `limit`."""
    if await record(key, window_seconds) > limit:
        raise _too_many(window_seconds)


async def ensure_below(key: str, limit: int, window_seconds: int = 60) -> None:
    """Refuses when `limit` events were already recorded, without counting this one.

    Used for login failures: only failed attempts are recorded, so a correct password is
    never refused because someone else guessed wrong a few times.
    """
    window = int(time.time() // window_seconds)
    if get_settings().rate_limit_backend == "postgres":
        count = await _peek_postgres(key, window)
    else:
        count = await _peek_redis(key, window)
    if count >= limit:
        raise _too_many(window_seconds)
