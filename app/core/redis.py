"""Shared async Redis client."""

from functools import lru_cache

from redis.asyncio import Redis

from app.core.config import get_settings


@lru_cache
def get_redis() -> "Redis":
    return Redis.from_url(get_settings().redis_url, decode_responses=True)


async def close_redis() -> None:
    """Close the shared client and forget it. A worker task runs in its own event loop, and
    a client made in one loop can't be used in the next ("Event loop is closed"), so each
    task starts with a fresh client and closes it at the end."""
    if get_redis.cache_info().currsize:
        client = get_redis()
        get_redis.cache_clear()
        await client.aclose()


async def check_redis() -> None:
    await get_redis().ping()
