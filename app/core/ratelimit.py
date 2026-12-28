"""Sliding-window rate limits in Redis."""

import time
import uuid

from app.core.http.errors import RateLimited
from app.core.redis import get_redis


async def count(key: str, window_s: int) -> int:
    r = get_redis()
    now = time.time()
    await r.zremrangebyscore(key, 0, now - window_s)
    return int(await r.zcard(key))


async def record(key: str, window_s: int) -> None:
    r = get_redis()
    now = time.time()
    pipe = r.pipeline()
    pipe.zadd(key, {f"{now}:{uuid.uuid4().hex[:8]}": now})
    pipe.expire(key, window_s)
    await pipe.execute()


async def hit(key: str, limit: int, window_s: int) -> None:
    """Count this request; refuse with 429 once the window holds `limit` requests."""
    if await count(key, window_s) >= limit:
        raise RateLimited(details={"retry_after": window_s})
    await record(key, window_s)


async def check(key: str, limit: int, window_s: int) -> None:
    """Refuse if `limit` events (such as failures) are already recorded; record nothing."""
    if await count(key, window_s) >= limit:
        raise RateLimited(details={"retry_after": window_s})


async def clear(key: str) -> None:
    await get_redis().delete(key)
