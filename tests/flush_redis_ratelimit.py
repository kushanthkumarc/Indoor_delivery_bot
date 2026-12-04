"""Flush the rate-limit keys in Upstash Redis.

Used by the e2e test scripts to start each run with a clean rate-limit
window. Connects using the same REDIS_URL that the live app uses
(including the auto-rediss:// upgrade for cloud providers).
"""
import asyncio

from app.core.config import settings
from app.db.redis import get_redis


async def main() -> None:
    redis = await get_redis()
    # Flush only auth-related keys (rate limit + blacklist), not the
    # whole DB (we may have other test data we want to keep).
    deleted = 0
    for pattern in ("auth:rate:*", "auth:blacklist:*"):
        async for key in redis.scan_iter(match=pattern, count=200):
            await redis.delete(key)
            deleted += 1
    print(f"Flushed {deleted} Redis key(s) (rate-limit + blacklist).")


asyncio.run(main())