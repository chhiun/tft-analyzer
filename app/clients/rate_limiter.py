import asyncio
import time
from collections import deque
from collections.abc import Callable


class SlidingWindowRateLimiter:
    """Async sliding-window rate limiter supporting multiple time windows.

    Riot's development API key enforces two limits simultaneously:
    - 20 requests every 1 second
    - 100 requests every 2 minutes (120 seconds)

    We default to slightly conservative limits (18/1s and 95/120s) to reduce
    the chance of hitting HTTP 429 due to network jitter.
    """

    def __init__(
        self,
        limits: list[tuple[int, float]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limits = limits or [(18, 1.0), (95, 120.0)]
        self._clock = clock
        self._windows: list[deque[float]] = [deque() for _ in self.limits]
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until a request slot is available in all configured windows."""
        while True:
            async with self._lock:
                now = self._clock()
                wait_seconds = 0.0

                for (max_requests, window_seconds), timestamps in zip(
                    self.limits, self._windows, strict=True
                ):
                    cutoff = now - window_seconds
                    while timestamps and timestamps[0] <= cutoff:
                        timestamps.popleft()

                    if len(timestamps) >= max_requests:
                        needed = (timestamps[0] + window_seconds) - now
                        wait_seconds = max(wait_seconds, needed)

                if wait_seconds <= 0.0:
                    for timestamps in self._windows:
                        timestamps.append(now)
                    return

            # Sleep outside the lock so other coroutines are not blocked from checking state.
            await asyncio.sleep(wait_seconds)
