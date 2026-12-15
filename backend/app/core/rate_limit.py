"""Fixed-window rate limiting backed by Redis (atomic INCR + EXPIRE in one pipeline)."""

import time

from fastapi import HTTPException, status

from app.core.redis import get_redis


async def hit(key: str, limit: int, window_seconds: int = 60) -> None:
    window = int(time.time() // window_seconds)
    redis_key = f"rl:{key}:{window}"
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.incr(redis_key)
        pipe.expire(redis_key, window_seconds + 1)
        count, _ = await pipe.execute()
    if int(count) > limit:
        retry_after = window_seconds - int(time.time()) % window_seconds
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
