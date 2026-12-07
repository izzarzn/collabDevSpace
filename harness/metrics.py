"""Process-wide counters and timers for the observability pipeline, served at /api/metrics.

Names are fixed strings; never put run ids, titles or other user data into them.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._timers: dict[str, list[float]] = {}  # name -> [count, total_ms, max_ms]

    def incr(self, name: str, value: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + value

    def observe_ms(self, name: str, ms: float) -> None:
        with self._lock:
            timer = self._timers.setdefault(name, [0, 0.0, 0.0])
            timer[0] += 1
            timer[1] += ms
            timer[2] = max(timer[2], ms)

    @contextmanager
    def timed(self, name: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.observe_ms(name, (time.perf_counter() - start) * 1000)

    def counter(self, name: str) -> int:
        with self._lock:
            return self._counters.get(name, 0)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(sorted(self._counters.items())),
                "timers": {name: {"count": int(c), "total_ms": round(t, 1), "avg_ms": round(t / c, 1) if c else 0.0,
                                  "max_ms": round(m, 1)}
                           for name, (c, t, m) in sorted(self._timers.items())},
            }


METRICS = Metrics()
