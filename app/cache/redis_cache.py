import json
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import get_settings

SUMMARY_CACHE_TTL_SECONDS = 600


def make_summary_cache_key(platform: str, puuid: str, limit: int, locale: str) -> str:
    return f"tft:summary:{platform.lower()}:{puuid}:{limit}:{locale}"


def make_player_cache_pattern(platform: str, puuid: str) -> str:
    return f"tft:summary:{platform.lower()}:{puuid}:*"


class RedisCache:
    """Thin async Redis cache wrapper with graceful fallback on Redis errors."""

    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client

    async def get_json(self, key: str) -> dict[str, Any] | None:
        try:
            raw = await self._redis.get(key)
        except RedisError:
            return None
        if raw is None:
            return None
        return json.loads(raw)

    async def set_json(
        self,
        key: str,
        value: dict[str, Any],
        ttl_seconds: int = SUMMARY_CACHE_TTL_SECONDS,
    ) -> None:
        try:
            await self._redis.set(key, json.dumps(value, ensure_ascii=False), ex=ttl_seconds)
        except RedisError:
            return

    async def delete_by_pattern(self, pattern: str) -> int:
        """Delete all keys matching pattern using SCAN (non-blocking vs KEYS)."""
        try:
            keys = [key async for key in self._redis.scan_iter(match=pattern)]
            if not keys:
                return 0
            return int(await self._redis.delete(*keys))
        except RedisError:
            return 0

    async def close(self) -> None:
        await self._redis.aclose()


_cache_instance: RedisCache | None = None


def get_redis_cache() -> RedisCache:
    global _cache_instance
    if _cache_instance is None:
        settings = get_settings()
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        _cache_instance = RedisCache(client)
    return _cache_instance


async def close_redis_cache() -> None:
    global _cache_instance
    if _cache_instance is not None:
        await _cache_instance.close()
        _cache_instance = None
