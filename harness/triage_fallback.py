"""Gives feedback the triage agent left waiting its default level after remediation.fallback_seconds."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .metrics import METRICS
from .workflow import TRIAGE, Engine

log = logging.getLogger("buildroom.triage_fallback")


class TriageFallback:
    def __init__(self, engine: Engine, *, sweep_seconds: float = 5.0, clock: Callable[[], float] = time.monotonic):
        self.engine = engine
        self.sweep_seconds = sweep_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], float] = {}  # (run id, triage id) -> when it was first seen waiting
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def fallback_seconds(self) -> int:
        return self.engine.pipeline.remediation.fallback_seconds

    def start(self) -> None:
        self._thread = threading.Thread(target=self._sweep_loop, name="triage-fallback-sweep", daemon=True)
        self._thread.start()

    def shutdown(self, timeout: float = 30) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def sweep(self) -> None:
        waiting = set(self.engine.store.run_ids_in_status(TRIAGE))
        with self._lock:
            self._seen = {k: v for k, v in self._seen.items() if k[0] in waiting}
        for run_id in sorted(waiting):
            try:
                self.process(run_id)
            except Exception:
                METRICS.incr("triage.fallback.errors")
                log.exception("Triage fallback for %s failed; will retry.", run_id)

    def _sweep_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sweep()
            except Exception:
                log.exception("Triage fallback sweep failed; will retry.")
            self._stop.wait(self.sweep_seconds)

    def _waited(self, run_id: str, triage_id: str) -> float:
        with self._lock:
            return self._clock() - self._seen.setdefault((run_id, triage_id), self._clock())

    def process(self, run_id: str) -> dict[str, Any] | None:
        """Route one run's waiting feedback with default levels if it is due. Returns the routing result, if any."""
        run = self.engine.store.get_run(run_id)
        triage = self.engine._open_triage(run["data"]) if run and run["status"] == TRIAGE else None
        if not triage or not self.fallback_seconds or self._waited(run_id, triage["id"]) < self.fallback_seconds:
            return None
        result = self.engine.fallback_route_feedback(
            run_id, triage["id"], f"Not routed within {self.fallback_seconds}s: default level.")
        if result is not None:
            METRICS.incr("triage.fallback")
        return result
