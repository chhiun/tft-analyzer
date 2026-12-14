import asyncio
import time

from app.clients.rate_limiter import SlidingWindowRateLimiter


async def test_rate_limiter_enforces_window_limit() -> None:
    limiter = SlidingWindowRateLimiter(limits=[(3, 0.15)])
    start = time.monotonic()

    for _ in range(4):
        await limiter.acquire()

    elapsed = time.monotonic() - start
    # The 4th acquire must wait until the 1st request exits the 0.15s window.
    assert elapsed >= 0.12


async def test_rate_limiter_allows_burst_within_limit() -> None:
    limiter = SlidingWindowRateLimiter(limits=[(5, 1.0)])
    start = time.monotonic()

    await asyncio.gather(*(limiter.acquire() for _ in range(5)))

    elapsed = time.monotonic() - start
    assert elapsed < 0.1
