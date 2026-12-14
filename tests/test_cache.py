from collections.abc import AsyncIterator

from redis.exceptions import ConnectionError as RedisConnectionError

from app.cache.redis_cache import RedisCache, make_summary_cache_key


class FakeRedis:
    """In-memory stand-in for testing RedisCache without needing a live Redis server."""

    def __init__(self, fail: bool = False) -> None:
        self.store: dict[str, str] = {}
        self.fail = fail

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise RedisConnectionError("Redis down")
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        if self.fail:
            raise RedisConnectionError("Redis down")
        self.store[key] = value

    async def scan_iter(self, match: str = "*") -> AsyncIterator[str]:
        if self.fail:
            raise RedisConnectionError("Redis down")
        prefix = match.rstrip("*")
        for k in list(self.store):
            if k.startswith(prefix):
                yield k

    async def delete(self, *keys: str) -> int:
        if self.fail:
            raise RedisConnectionError("Redis down")
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed

    async def aclose(self) -> None:
        return


async def test_redis_cache_roundtrip_and_invalidation() -> None:
    fake = FakeRedis()
    cache = RedisCache(fake)  # type: ignore[arg-type]

    key = make_summary_cache_key("tw2", "puuid-1", 20, "zh_TW")
    assert await cache.get_json(key) is None

    payload = {"games_analyzed": 20, "avg_placement": 4.0}
    await cache.set_json(key, payload)
    assert await cache.get_json(key) == payload

    deleted = await cache.delete_by_pattern("tft:summary:tw2:puuid-1:*")
    assert deleted == 1
    assert await cache.get_json(key) is None


async def test_redis_cache_graceful_fallback_when_redis_unavailable() -> None:
    cache = RedisCache(FakeRedis(fail=True))  # type: ignore[arg-type]

    # None of these should raise even when Redis is unreachable
    assert await cache.get_json("any-key") is None
    await cache.set_json("any-key", {"ok": True})
    assert await cache.delete_by_pattern("tft:*") == 0
