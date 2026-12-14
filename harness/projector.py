"""Projection bus: keeps views/ in step with raw/ without blocking the workflow.

Two lanes per run, each with single-writer ownership:
- Fast lane (every event, deterministic): sole writer of views/ui_manifest.json and views/dev_report.md.
  Coalesces bursts with a dirty flag so at most one render per run runs at a time.
- Synthesis lane (milestones, async): sole writer of raw/artifacts/synthesis_cache.json and
  views/stakeholder_summary.md. Each output has at most one job in flight per run; milestones that arrive
  meanwhile only raise its target, and the job catches up once. The stakeholder summary starts only after
  the dev rationale for its target is done (or failed) and the fast lane has rendered it. Synthesis is
  skipped when its input fingerprint has not changed.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from . import views
from .llm import track_usage
from .metrics import METRICS
from .run_store import SYNTHESIS_CACHE, RunStore

if TYPE_CHECKING:
    from .llm import LLMClient

log = logging.getLogger("buildroom.projector")

MILESTONES = {"spec_submitted", "plan_submitted", "checks_completed", "review_passed", "review_failed",
              "run_completed", "run_escalated", "run_cancelled"}
TERMINAL_STATUSES = {"completed", "escalated", "cancelled"}


class _RunState:
    def __init__(self, dev_synthesized_seq: int):
        self.cond = threading.Condition()  # the per-run lock
        self.dirty = False
        self.fast_scheduled = False
        self.settled_seq = 0  # highest seq rendered together with a dev rationale at least that new
        self.dev_target = 0
        self.dev_running = False
        self.dev_done_seq = 0  # success, skip and failure all count as done
        self.dev_synthesized_seq = dev_synthesized_seq
        self.stakeholder_target = 0
        self.stakeholder_running = False
        self.stakeholder_done_seq = 0
        self.stakeholder_synthesized_seq = 0
        self.stakeholder_input_hash: str | None = None
        self.terminal = False
        self.retire_scheduled = False
        self.retired = False

    def idle(self) -> bool:
        return (not self.dirty and not self.fast_scheduled and not self.dev_running and not self.stakeholder_running
                and self.dev_done_seq >= self.dev_target and self.stakeholder_done_seq >= self.stakeholder_target)


class Projector:
    def __init__(self, run_store: RunStore, llm: LLMClient | None = None, *,
                 dev_synth: Callable[[list[dict[str, Any]]], str] | None = None,
                 stakeholder_synth: Callable[[dict[str, Any], str], str] | None = None,
                 on_render: Callable[[str], None] | None = None,
                 workers: int = 4):
        self.run_store = run_store
        self.on_render = on_render
        self.dev_synth = dev_synth or (lambda events: views.synthesize_dev_rationale(events, llm))
        self.stakeholder_synth = stakeholder_synth or (
            lambda manifest, report: views.project_stakeholder_summary(manifest, report, llm))
        self._fast = ThreadPoolExecutor(workers, thread_name_prefix="br-fast")
        self._synth = ThreadPoolExecutor(workers, thread_name_prefix="br-synth")
        self._teardown = ThreadPoolExecutor(2, thread_name_prefix="br-teardown")
        self._states: dict[str, _RunState] = {}
        self._guard = threading.Lock()
        self._closed = False

    # --------------------------------------------------------------- bus
    def notify(self, run_id: str, seq: int, event_type: str) -> None:
        """Called after every append to raw/events.jsonl. Never blocks on rendering or synthesis."""
        if self._closed:
            return
        state = self._state(run_id)
        self._mark_dirty(run_id, state)
        if event_type in MILESTONES:
            self._schedule_synthesis(run_id, state, seq)

    def reproject(self, run_id: str) -> None:
        """Re-render all three views from raw/ (after a backfill or when views/ was lost)."""
        self.run_store.invalidate(run_id)
        state = self._state(run_id)
        events = self.run_store.read_events(run_id)
        with state.cond:
            state.settled_seq = 0  # the summary must wait for the fresh render
            state.stakeholder_done_seq = 0  # views/ may be gone, so summarize again
        self._mark_dirty(run_id, state)
        if events:
            self._schedule_synthesis(run_id, state, events[-1]["seq"])

    def drain(self, run_id: str, timeout: float = 30) -> bool:
        """Wait until both lanes have flushed everything queued for the run. True when idle."""
        with self._guard:
            state = self._states.get(run_id)
        if state is None:
            return True
        with state.cond:
            return state.cond.wait_for(state.idle, timeout)

    def shutdown(self, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        with self._guard:
            run_ids = list(self._states)
        for run_id in run_ids:
            if not self.drain(run_id, max(deadline - time.monotonic(), 0)):
                log.warning("Views of %s were not fully flushed before shutdown.", run_id)
        self._closed = True
        for state in list(self._states.values()):
            with state.cond:
                state.cond.notify_all()
        self._teardown.shutdown(wait=False, cancel_futures=True)
        self._synth.shutdown(wait=True, cancel_futures=True)
        self._fast.shutdown(wait=True, cancel_futures=True)

    def tracked_runs(self) -> int:
        with self._guard:
            return len(self._states)

    # ------------------------------------------------------------ internals
    def _retire(self, run_id: str) -> None:
        """Forget a finished run's state once both lanes are idle; a later event recreates it."""
        idle = self.drain(run_id)
        with self._guard:
            state = self._states.get(run_id)
            if state is None:
                return
            with state.cond:
                if idle and state.idle():
                    state.retired = True
                    del self._states[run_id]
                else:
                    state.retire_scheduled = False  # the next render of the run tries again

    def _state(self, run_id: str) -> _RunState:
        with self._guard:
            state = self._states.get(run_id)
        if state is not None:
            return state
        self.run_store.run_dir(run_id)  # resolve the run folder now, so no store lookups happen under the run lock
        cache = self.run_store.read_synthesis_cache(run_id) or {}
        seq = cache.get("seq") if isinstance(cache.get("seq"), int) else 0
        with self._guard:
            return self._states.setdefault(run_id, _RunState(seq))

    @staticmethod
    def _submit(executor: ThreadPoolExecutor, fn: Callable[..., Any], *args: Any) -> bool:
        try:
            executor.submit(fn, *args)
            return True
        except RuntimeError:  # executor already shut down
            return False

    def _mark_dirty(self, run_id: str, state: _RunState) -> None:
        with state.cond:
            retired = state.retired
            if not retired:
                state.dirty = True
                if state.fast_scheduled:
                    return
                state.fast_scheduled = True
        if retired:  # retired between lookup and use: switch to the fresh state
            self._mark_dirty(run_id, self._state(run_id))
            return
        if not self._submit(self._fast, self._fast_loop, run_id, state):
            with state.cond:
                state.fast_scheduled = False
                state.dirty = False
                state.stakeholder_done_seq = max(state.stakeholder_done_seq, state.stakeholder_target)  # never renders
                state.cond.notify_all()

    def _fast_loop(self, run_id: str, state: _RunState) -> None:
        while True:
            with state.cond:
                if not state.dirty:
                    state.fast_scheduled = False
                    state.cond.notify_all()
                    retire = state.terminal and not state.retire_scheduled
                    state.retire_scheduled |= retire
                    break
                state.dirty = False
                dev_seen = state.dev_done_seq
            try:
                with METRICS.timed("projector.render"):
                    seq, status = self._render_fast(run_id)
                settled = min(seq, dev_seen)
            except Exception:
                METRICS.incr("projector.render_failed")
                log.exception("Fast-lane render failed for %s", run_id)
                status, settled = None, dev_seen  # never hold the summary back on a broken render
            with state.cond:
                if status is not None:
                    state.terminal = status in TERMINAL_STATUSES
                state.settled_seq = max(state.settled_seq, settled)
                target = self._claim_stakeholder(state)
                state.cond.notify_all()
            if target:
                self._start_stakeholder(run_id, state, target)
        if retire and not self._submit(self._teardown, self._retire, run_id):
            with state.cond:
                state.retire_scheduled = False

    def _render_fast(self, run_id: str) -> tuple[int, str]:
        events = self.run_store.read_events(run_id)
        cache = self.run_store.read_synthesis_cache(run_id)
        manifest = views.project_ui_manifest(events)
        report_changed = self.run_store.write_view(run_id, "dev_report.md", views.project_dev_report(events, cache))
        changed = self.run_store.write_view(run_id, "ui_manifest.json",
                                            json.dumps(manifest, indent=2, ensure_ascii=False))
        METRICS.incr("projector.views_written", report_changed + changed)
        METRICS.incr("projector.views_unchanged", 2 - report_changed - changed)
        if changed and self.on_render is not None:
            try:
                self.on_render(run_id)
            except Exception:
                log.exception("on_render callback failed for %s", run_id)
        return manifest["seq"], manifest["status"]

    def _schedule_synthesis(self, run_id: str, state: _RunState, target_seq: int) -> None:
        with state.cond:
            retired = state.retired
            if not retired:
                state.dev_target = max(state.dev_target, target_seq)
                state.stakeholder_target = max(state.stakeholder_target, target_seq)
                start_dev = not state.dev_running
                state.dev_running = True
        if retired:
            self._schedule_synthesis(run_id, self._state(run_id), target_seq)
            return
        if not start_dev:
            METRICS.incr("synthesis.coalesced")
        if start_dev and not self._submit(self._synth, self._dev_job, run_id, state):
            with state.cond:
                state.dev_running = False
                state.dev_done_seq = max(state.dev_done_seq, state.dev_target)
                state.stakeholder_done_seq = max(state.stakeholder_done_seq, state.stakeholder_target)
                state.cond.notify_all()

    def _dev_job(self, run_id: str, state: _RunState) -> None:
        while True:
            with state.cond:
                target = state.dev_target
                if target <= state.dev_done_seq:
                    state.dev_running = False
                    state.cond.notify_all()
                    return
            try:
                self._synthesize_dev(run_id, state, target)
            except Exception:
                METRICS.incr("synthesis.dev.failed")
                log.exception("Dev synthesis failed for %s", run_id)
            with state.cond:
                state.dev_done_seq = max(state.dev_done_seq, target)
            self._mark_dirty(run_id, state)  # the re-render picks up the prose, then starts the summary

    def _synthesize_dev(self, run_id: str, state: _RunState, target_seq: int) -> None:
        events = [e for e in self.run_store.read_events(run_id) if e["seq"] <= target_seq]
        fingerprint = views.dev_fingerprint(events)
        if (self.run_store.read_synthesis_cache(run_id) or {}).get("input_hash") == fingerprint:
            METRICS.incr("synthesis.dev.skipped_unchanged")
            log.info("Dev synthesis inputs unchanged for %s; skipping", run_id)
            return
        with METRICS.timed("synthesis.dev"), track_usage() as usage:
            prose = self.dev_synth(events)
        with state.cond:
            if target_seq < state.dev_synthesized_seq:
                METRICS.incr("synthesis.dev.stale_discarded")
                log.info("Discarding stale dev synthesis for %s (seq %d < %d)", run_id, target_seq,
                         state.dev_synthesized_seq)
                return
            cache = {"seq": target_seq, "decisions": prose, "input_hash": fingerprint}
            if usage["calls"]:
                cache["usage"] = usage
            self.run_store.write_artifact(run_id, SYNTHESIS_CACHE, json.dumps(cache, indent=2))
            state.dev_synthesized_seq = target_seq

    @staticmethod
    def _claim_stakeholder(state: _RunState) -> int:
        """Call under state.cond. Returns the target to summarize now (and marks it running), or 0."""
        target = state.stakeholder_target
        if (state.stakeholder_running or target <= state.stakeholder_done_seq or state.dev_done_seq < target
                or state.settled_seq < target):
            return 0
        state.stakeholder_running = True
        return target

    def _start_stakeholder(self, run_id: str, state: _RunState, target: int) -> None:
        if not self._submit(self._synth, self._stakeholder_job, run_id, state, target):
            with state.cond:
                state.stakeholder_running = False
                state.stakeholder_done_seq = max(state.stakeholder_done_seq, state.stakeholder_target)
                state.cond.notify_all()

    def _stakeholder_job(self, run_id: str, state: _RunState, target: int) -> None:
        while target:
            try:
                self._synthesize_stakeholder(run_id, state, target)
            except Exception:
                METRICS.incr("synthesis.stakeholder.failed")
                log.exception("Stakeholder synthesis failed for %s", run_id)
            with state.cond:
                state.stakeholder_done_seq = max(state.stakeholder_done_seq, target)
                state.stakeholder_running = False
                target = self._claim_stakeholder(state)
                state.cond.notify_all()

    def _synthesize_stakeholder(self, run_id: str, state: _RunState, target_seq: int) -> None:
        manifest_text = self.run_store.read_view(run_id, "ui_manifest.json")
        manifest = json.loads(manifest_text) if manifest_text else {}
        report = self.run_store.read_view(run_id, "dev_report.md") or ""
        fingerprint = views.stable_fingerprint(manifest, report)
        if (fingerprint == state.stakeholder_input_hash
                and self.run_store.view_path(run_id, "stakeholder_summary.md").exists()):
            METRICS.incr("synthesis.stakeholder.skipped_unchanged")
            log.info("Stakeholder summary inputs unchanged for %s; skipping", run_id)
            return
        with METRICS.timed("synthesis.stakeholder"):
            summary = self.stakeholder_synth(manifest, report)
        with state.cond:
            if target_seq < state.stakeholder_synthesized_seq:
                METRICS.incr("synthesis.stakeholder.stale_discarded")
                log.info("Discarding stale stakeholder summary for %s (seq %d < %d)", run_id, target_seq,
                         state.stakeholder_synthesized_seq)
                return
            self.run_store.write_view(run_id, "stakeholder_summary.md", summary)
            state.stakeholder_synthesized_seq = target_seq
            state.stakeholder_input_hash = fingerprint
