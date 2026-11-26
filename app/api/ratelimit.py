"""Small in-memory rate limiter for the authentication endpoints.

Slows down password guessing and mass registration. State is per process, which
is enough for the single API container of this deployment; behind several
replicas it should be replaced by a shared store.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.config import get_settings

WINDOW_SECONDS = 60.0


class SlidingWindowLimiter:
    def __init__(self, window: float = WINDOW_SECONDS, clock=time.monotonic) -> None:
        self.window = window
        self._clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> float:
        """Register an attempt. Returns 0 when allowed, else seconds until the next free slot."""
        now = self._clock()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= limit:
                return max(0.1, self.window - (now - hits[0]))
            hits.append(now)
            if len(self._hits) > 10_000:  # forget idle clients, keep memory bounded
                for stale in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window]:
                    del self._hits[stale]
            return 0.0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


auth_limiter = SlidingWindowLimiter()


def limit_auth_attempts(request: Request) -> None:
    """FastAPI dependency: at most AUTH_RATE_LIMIT_PER_MINUTE attempts per client address and endpoint."""
    limit = get_settings().auth_rate_limit_per_minute
    if limit <= 0:
        return
    client = request.client.host if request.client else "unknown"
    retry_after = auth_limiter.hit(f"{client}:{request.url.path}", limit)
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Слишком много попыток. Подождите минуту и попробуйте снова",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
