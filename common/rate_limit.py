"""In-process sliding window used by the new v1 routes.

Flask-Limiter still wraps the routes. This counter is what the tests assert,
and it still applies when the global limiter is disabled.
"""

from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_hits: dict[str, list[float]] = {}


def reset_rate_limits() -> None:
    with _lock:
        _hits.clear()


def allow(key: str, limit: int, window_seconds: float = 60.0) -> bool:
    now = time.monotonic()
    with _lock:
        bucket = [stamp for stamp in _hits.get(key, []) if now - stamp < window_seconds]
        if len(bucket) >= limit:
            _hits[key] = bucket
            return False
        bucket.append(now)
        _hits[key] = bucket
        return True
