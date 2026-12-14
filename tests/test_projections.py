from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from harness import run_store as run_store_module
from harness import views
from harness.api import create_app
from harness.checks import Capture, run_checks
from harness.llm import LLMClient
from harness.metrics import METRICS
from harness.pipeline import CheckRules
from harness.policy import HarnessError
from harness.projector import Projector
from harness.repo import sync_workspace
from harness.run_store import RunStore, repo_slug, validate_segment
from harness.store import Store
from test_workflow import PASS, REVIEW_OK, pass_preview_gate, pass_security, start, to_gate_plan

KNOWN_SECRET = "s3cr3t-known-value"
GH_TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz123456"


@pytest.fixture
def run_store(engine, settings) -> RunStore:
    return RunStore(settings.runs_dir, engine.store, [KNOWN_SECRET])


@pytest.fixture
def wired(engine, run_store):
    """Build a Projector on the run store; with hook=True every SQLite commit is mirrored too."""
    projectors: list[Projector] = []

    def make(hook: bool = True, **kwargs) -> Projector:
        projector = Projector(run_store, **kwargs)
        run_store.subscribe(projector.notify)
        if hook:
            engine.store.add_commit_hook(run_store.mirror)
        projectors.append(projector)
        return projector

    yield make
    for projector in projectors:
        projector.shutdown(5)


def wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def manifest(run_store: RunStore, run_id: str) -> dict | None:
    text = run_store.read_view(run_id, "ui_manifest.json")
    return json.loads(text) if text else None


def raw_event(run_id: str, type_: str, stage: str, payload: dict | None = None) -> dict:
    return {"run_id": run_id, "type": type_, "stage": stage, "actor": "agent:asha", "actor_kind": "agent",
            "payload": payload or {}, "created_at": "2026-01-01T00:00:00+00:00"}


def finish(engine, people, run_id: str) -> None:
    agent = people["asha_agent"]
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    pass_preview_gate(engine, people, run_id)
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")


def test_parallel_capture_and_drain_flushes_summary_on_done(engine, people, run_store, wired):
    release = threading.Event()

    def slow_summary(ui_manifest, dev_report):
        release.wait(10)
        return views.project_stakeholder_summary(ui_manifest, dev_report)

    projector = wired(stakeholder_synth=slow_summary)
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)  # the workflow is not blocked by the stalled synthesis

    sqlite_ids = [e["id"] for e in engine.store.run_events(run_id)]
    assert [e["seq"] for e in run_store.read_events(run_id)] == sqlite_ids
    wait_for(lambda: (manifest(run_store, run_id) or {}).get("seq") == sqlite_ids[-1])
    assert run_store.read_view(run_id, "stakeholder_summary.md") is None

    m = manifest(run_store, run_id)
    assert m["status"] == "waiting_approval" and m["current_step"] == "Discovery"
    assert [s["name"] for s in m["steps"]] == list(views.STEPS)
    assert m["steps"][0]["status"] == "waiting"
    ids = [e["id"] for e in m["steps"][0]["entries"]]
    assert ids[0].startswith("spec-v") and ids[-1].startswith("plan-v")

    release.set()
    finish(engine, people, run_id)
    assert projector.drain(run_id, timeout=15)

    m = manifest(run_store, run_id)
    assert m["status"] == "completed" and all(s["status"] == "done" for s in m["steps"])
    summary = run_store.read_view(run_id, "stakeholder_summary.md")
    assert "Finished" in summary and "/" not in summary
    assert "## Decisions & Remediation" in run_store.read_view(run_id, "dev_report.md")


def test_milestone_burst_coalesces_into_one_catch_up_synthesis(engine, people, run_store, wired):
    v1_started, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def dev_synth(events):
        latest = [e["payload"]["path"] for e in events if e["type"] == "plan_submitted"][-1]
        calls.append(latest)
        if latest.endswith("plan_v1.md"):
            v1_started.set()
            release.wait(10)
        return f"Chose {latest}"

    projector = wired(hook=False, dev_synth=dev_synth)
    run_id = start(engine, people)
    task = [{"id": "T1", "title": "Do it", "ac_ids": ["AC-1"]}]

    def plan(seq: int, version: int, trigger: str) -> None:
        run_store.append_event(run_id, seq, raw_event(run_id, "plan_submitted", "plan", {
            "id": f"plan-v{version}", "status": "active", "triggered_by": trigger,
            "path": f"specs/plan_v{version}.md", "tasks": task}))

    run_store.append_event(run_id, 1, raw_event(run_id, "run_started", "intake", {"title": "Leave widget"}))
    run_store.append_event(run_id, 2, raw_event(run_id, "stage_started", "plan"))
    plan(3, 1, "initial")
    assert v1_started.wait(5)
    run_store.append_event(run_id, 4, raw_event(run_id, "approval_rejected", "gate_plan", {"comment": "Smaller"}))
    plan(5, 2, "approval_rejected#4")
    run_store.append_event(run_id, 6, raw_event(run_id, "approval_rejected", "gate_plan", {"comment": "Smaller"}))
    plan(7, 3, "approval_rejected#6")
    assert calls == ["specs/plan_v1.md"]  # one job in flight; the burst only raised its target
    assert not projector.drain(run_id, timeout=0.2)

    release.set()
    assert projector.drain(run_id, timeout=10)
    assert calls == ["specs/plan_v1.md", "specs/plan_v3.md"]
    cache = run_store.read_synthesis_cache(run_id)
    assert cache["seq"] == 7 and cache["decisions"] == "Chose specs/plan_v3.md"
    report = run_store.read_view(run_id, "dev_report.md")
    assert "Chose specs/plan_v3.md" in report and "Chose specs/plan_v1.md" not in report


def test_summary_waits_for_the_dev_rationale_of_its_target(engine, people, run_store, wired):
    release = threading.Event()
    reports: list[str] = []

    def dev_synth(events):
        release.wait(10)
        return f"Rationale up to #{events[-1]['seq']}"

    def stakeholder_synth(ui_manifest, dev_report):
        reports.append(dev_report)
        return views.project_stakeholder_summary(ui_manifest, dev_report)

    projector = wired(dev_synth=dev_synth, stakeholder_synth=stakeholder_synth)
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    last = engine.store.run_events(run_id)[-1]["id"]
    wait_for(lambda: (manifest(run_store, run_id) or {}).get("seq") == last)
    assert not projector.drain(run_id, timeout=0.3)  # the summary is wanted, so the run is not idle
    assert reports == [] and run_store.read_view(run_id, "stakeholder_summary.md") is None

    release.set()
    assert projector.drain(run_id, timeout=10)
    assert reports and all("Rationale up to #" in r for r in reports)
    assert f"Rationale up to #{run_store.read_synthesis_cache(run_id)['seq']}" in reports[-1]
    assert run_store.read_view(run_id, "stakeholder_summary.md")


def test_summary_still_runs_when_the_dev_rationale_fails(engine, people, run_store, wired, caplog):
    def broken(events):
        raise RuntimeError("model unavailable")

    projector = wired(dev_synth=broken)
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    assert projector.drain(run_id, timeout=10)
    assert run_store.read_view(run_id, "stakeholder_summary.md")
    assert views.SYNTHESIS_PENDING in run_store.read_view(run_id, "dev_report.md")
    assert "Dev synthesis failed" in caplog.text


def test_unchanged_inputs_skip_synthesis(engine, people, run_store, wired):
    dev_calls: list[int] = []
    summary_calls: list[int] = []
    projector = wired(dev_synth=lambda events: dev_calls.append(1) or "- Rationale",
                      stakeholder_synth=lambda m, r: summary_calls.append(1) or "Summary\n")
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    projector.reproject(run_id)  # brings the summary up to the final manifest
    assert projector.drain(run_id, timeout=10)
    counts = (len(dev_calls), len(summary_calls))

    projector.reproject(run_id)
    assert projector.drain(run_id, timeout=10)
    assert (len(dev_calls), len(summary_calls)) == counts

    shutil.rmtree(run_store.run_dir(run_id) / "views")
    projector.reproject(run_id)
    assert projector.drain(run_id, timeout=10)
    assert (len(dev_calls), len(summary_calls)) == (counts[0], counts[1] + 1)
    assert run_store.read_view(run_id, "stakeholder_summary.md") == "Summary\n"

    restarted = wired(hook=False, dev_synth=lambda events: dev_calls.append(1) or "- Rationale")
    restarted.reproject(run_id)
    assert restarted.drain(run_id, timeout=10)
    assert len(dev_calls) == counts[0]  # the input hash persisted in synthesis_cache.json


def test_synthesis_records_token_usage_and_metrics(engine, people, run_store, wired):
    reply = {"choices": [{"message": {"content": "- Rationale"}}], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}
    llm = LLMClient("https://llm.example/v1", None, "m",
                    transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply)))
    written = METRICS.counter("projector.views_written")
    projector = wired(dev_synth=lambda events: views.synthesize_dev_rationale(events, llm))
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    assert projector.drain(run_id, timeout=10)
    cache = run_store.read_synthesis_cache(run_id)
    assert cache["decisions"] == "- Rationale"
    assert cache["usage"] == {"calls": 1, "prompt_tokens": 11, "completion_tokens": 7}
    assert METRICS.counter("projector.views_written") > written
    assert METRICS.snapshot()["timers"]["projector.render"]["count"] > 0
    llm.close()


def test_corrupt_trailing_line_is_ignored(engine, people, run_store, caplog):
    run_id = start(engine, people)
    for seq, (type_, stage) in enumerate(
            [("run_started", "intake"), ("stage_completed", "intake"), ("stage_started", "repo_scan")], 1):
        run_store.append_event(run_id, seq, raw_event(run_id, type_, stage))
    path = run_store.run_dir(run_id) / "raw" / "events.jsonl"
    with open(path, "ab") as f:
        f.write(b'{"seq": 4, "type": "stage_sta')  # SIGKILL mid-write

    events = run_store.read_events(run_id)
    assert [e["seq"] for e in events] == [1, 2, 3]
    assert "truncated trailing line" in caplog.text
    m = views.project_ui_manifest(events)
    assert m["seq"] == 3 and m["current_step"] == "Discovery" and m["steps"][0]["status"] == "active"

    run_store.append_event(run_id, 5, raw_event(run_id, "agent_note", "repo_scan", {"message": "hi"}))
    assert [e["seq"] for e in run_store.read_events(run_id)] == [1, 2, 3, 5]


def test_crash_gap_backfill_and_reproject(engine, people, run_store, wired):
    projector = wired()
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    assert projector.drain(run_id, timeout=10)

    run_dir = run_store.run_dir(run_id)
    shutil.rmtree(run_dir / "views")
    path = run_dir / "raw" / "events.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:-1]) + lines[-1][: len(lines[-1]) // 2])  # last event half-written

    assert run_store.sync_from_sqlite(run_id) == 1
    assert path.read_bytes().endswith(b"\n")
    sqlite_ids = [e["id"] for e in engine.store.run_events(run_id)]
    assert [e["seq"] for e in run_store.read_events(run_id)] == sqlite_ids
    assert run_store.sync_from_sqlite(run_id) == 0

    projector.reproject(run_id)
    assert projector.drain(run_id, timeout=10)
    assert manifest(run_store, run_id)["seq"] == sqlite_ids[-1]
    report = run_store.read_view(run_id, "dev_report.md")
    assert f"specs/{run_id}/plan.md" in report and views.SYNTHESIS_PENDING not in report
    assert run_store.read_view(run_id, "stakeholder_summary.md")


def test_incremental_reads_match_a_full_parse(engine, people, run_store, monkeypatch):
    run_id = start(engine, people)
    path = run_store.run_dir(run_id) / "raw" / "events.jsonl"
    for seq in (1, 2, 3):
        run_store.append_event(run_id, seq, raw_event(run_id, "agent_note", "intake", {"n": seq}))
    assert [e["seq"] for e in run_store.read_events(run_id)] == [1, 2, 3]

    parsed: list[int] = []
    real_parse = run_store_module._parse_lines
    monkeypatch.setattr(run_store_module, "_parse_lines",
                        lambda data, where: parsed.append(len(data)) or real_parse(data, where))
    run_store.append_event(run_id, 6, raw_event(run_id, "agent_note", "intake", {"n": 6}))
    run_store.append_event(run_id, 4, raw_event(run_id, "agent_note", "intake", {"n": 4}))  # out-of-order backfill
    run_store.append_event(run_id, 4, raw_event(run_id, "agent_note", "intake", {"n": 99}))  # duplicate seq
    events = run_store.read_events(run_id)
    assert 0 < sum(parsed) < path.stat().st_size  # only the new bytes were parsed
    assert events == real_parse(path.read_bytes(), "full")
    assert [e["seq"] for e in events] == [1, 2, 3, 4, 6] and events[3]["payload"] == {"n": 4}

    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:2]))  # rewritten outside the harness
    assert [e["seq"] for e in run_store.read_events(run_id)] == [1, 2]


def test_event_cache_is_bounded_and_invalidated(engine, people, settings):
    store = RunStore(settings.runs_dir, engine.store, max_cached_runs=2, max_cached_events=5)
    run_ids = [start(engine, people) for _ in range(3)]
    for run_id in run_ids:
        for seq in (1, 2):
            store.append_event(run_id, seq, raw_event(run_id, "agent_note", "intake"))
        assert len(store.read_events(run_id)) == 2
    assert list(store._caches) == run_ids[1:] and store._cached_events == 4

    for seq in (3, 4):
        store.append_event(run_ids[2], seq, raw_event(run_ids[2], "agent_note", "intake"))
        store.read_events(run_ids[2])
    assert list(store._caches) == run_ids[2:] and store._cached_events == 4

    store.invalidate(run_ids[2])
    assert not store._caches and store._cached_events == 0
    assert len(store.read_events(run_ids[0])) == 2  # evicted runs are read again from disk


def test_unchanged_views_are_not_rewritten(engine, people, run_store):
    run_id = start(engine, people)
    path = run_store.view_path(run_id, "dev_report.md")
    assert run_store.write_view(run_id, "dev_report.md", f"# Report {KNOWN_SECRET}\n")
    stamp = path.stat().st_mtime_ns
    assert not run_store.write_view(run_id, "dev_report.md", f"# Report {KNOWN_SECRET}\n")
    assert path.stat().st_mtime_ns == stamp and KNOWN_SECRET not in path.read_text(encoding="utf-8")
    assert run_store.write_view(run_id, "dev_report.md", "# Report v2\n")

    shutil.rmtree(path.parent)
    assert run_store.write_view(run_id, "dev_report.md", "# Report v2\n")
    assert path.read_text(encoding="utf-8") == "# Report v2\n"


def test_startup_check_finds_gaps_corrupt_tails_and_failed_mirrors(engine, people, run_store, wired, monkeypatch):
    wired()
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    path = run_store.run_dir(run_id) / "raw" / "events.jsonl"
    assert not run_store.needs_sync(run_id)

    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:3] + lines[4:]))  # an event lost in the middle, the tail still matches
    assert run_store.needs_sync(run_id)
    assert run_store.sync_from_sqlite(run_id) == 1
    assert not run_store.needs_sync(run_id)  # the backfilled event now sits out of order at the end

    with open(path, "ab") as f:
        f.write(b'{"seq": 99, "ty')  # SIGKILL mid-write
    assert run_store.needs_sync(run_id)
    assert run_store.sync_from_sqlite(run_id) == 0 and not run_store.needs_sync(run_id)

    def broken_append(*_):
        raise OSError("disk full")

    monkeypatch.setattr(run_store_module, "_append_line", broken_append)
    engine.store.log_event(type="agent_note", run_id=run_id, actor="agent:asha", actor_kind="agent", payload={})
    monkeypatch.undo()
    marker = path.parent / run_store_module.NEEDS_SYNC
    assert marker.exists() and run_store.needs_sync(run_id)
    assert run_store.sync_from_sqlite(run_id) == 1
    assert not marker.exists() and not run_store.needs_sync(run_id)


def test_finished_run_state_is_released(engine, people, run_store, wired):
    projector = wired()
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    finish(engine, people, run_id)
    wait_for(lambda: run_id not in projector._states, timeout=15)

    engine.store.log_event(type="agent_note", run_id=run_id, actor="agent:asha", actor_kind="agent", payload={})
    wait_for(lambda: (manifest(run_store, run_id) or {}).get("seq") == engine.store.run_events(run_id)[-1]["id"])
    wait_for(lambda: run_id not in projector._states, timeout=15)


def test_secrets_are_masked_in_events_and_files_are_private(engine, people, run_store, wired):
    wired()
    run_id = start(engine, people)
    engine.note(people["asha_agent"], run_id, f"token {GH_TOKEN} and {KNOWN_SECRET}")
    run_dir = run_store.run_dir(run_id)
    text = (run_dir / "raw" / "events.jsonl").read_text(encoding="utf-8")
    assert GH_TOKEN not in text and KNOWN_SECRET not in text and "***" in text
    assert run_dir.parent.parent == run_store.root and run_dir.parent.name == "org-repo"
    if os.name != "nt":
        assert (run_dir.stat().st_mode & 0o777) == 0o700
        assert ((run_dir / "raw" / "events.jsonl").stat().st_mode & 0o777) == 0o600


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_check_capture_masks_logs_excludes_lockfiles_and_keeps_workspace_clean(tmp_path, engine, people, run_store,
                                                                               settings):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "user.email", "t@example.com")
    _git(origin, "config", "user.name", "t")
    (origin / "ok.py").write_text("print('ok')\n")
    (origin / "package-lock.json").write_text("{}\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "init")
    base = _git(origin, "rev-parse", "HEAD")
    _git(origin, "checkout", "-qb", "buildroom/br-x")
    (origin / "package-lock.json").write_text('{"lockfile-content-marker": true}\n')
    (origin / "src").mkdir()
    (origin / "src" / "clock.py").write_text("def tick():\n    return 1\n")
    (origin / "tests").mkdir()
    (origin / "tests" / "test_clock.py").write_text("def test_tick():\n    assert True\n")
    (origin / "check_test.py").write_text(
        f"print('using {GH_TOKEN} and {KNOWN_SECRET}')\n"
        "print('PASSED tests/test_clock.py::test_tick')\n"
        "print('1 passed in 0.01s')\n"
    )
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "feature")
    sha = _git(origin, "rev-parse", "HEAD")

    run_id = engine.start_run(people["asha_agent"], "Clock", "Add a clock helper", str(origin))["id"]
    dest = settings.workspaces_dir / run_id
    sync_workspace(str(origin), dest, "buildroom/br-x", None, sha)
    py = sys.executable
    profile = {"install": None, "commands": {"build": [py, "ok.py"], "test": [py, "check_test.py"]}}
    outcome = run_checks(dest, profile, CheckRules(optional=[]), [KNOWN_SECRET],
                         Capture(run_store, run_id, 1, base, sha))

    assert outcome["passed"]
    assert outcome["artifact_refs"] == ["attempt-1.patch", "attempt-1-build.log", "attempt-1-test.log"]
    patch = run_store.read_artifact(run_id, "attempt-1.patch")
    assert "src/clock.py" in patch and "tests/test_clock.py" in patch
    assert "package-lock.json" not in patch and "lockfile-content-marker" not in patch
    log_text = run_store.read_artifact(run_id, "attempt-1-test.log")
    assert GH_TOKEN not in log_text and KNOWN_SECRET not in log_text and "***" in log_text
    tests = outcome["tests"]
    assert (tests["source"], tests["passed"], tests["failed"]) == ("pytest", 1, 0)
    assert tests["passed_cases"] == ["tests/test_clock.py::test_tick"]
    assert {"status": "M", "path": "package-lock.json"} in outcome["changed_files"]
    assert all("log" not in r for r in outcome["results"])

    assert _git(dest, "status", "--porcelain") == ""
    assert not [p for p in dest.rglob("attempt-*")]
    assert not run_store.run_dir(run_id).resolve().is_relative_to(settings.workspaces_dir.resolve())


def test_development_step_records_build_versions():
    steps = [("run_started", "intake", {}), ("stage_started", "build", {}),
             ("stage_completed", "build", {"summary": "Implemented T1-T2 tests-first"}),
             ("stage_started", "quality", {})]
    events = [{**raw_event("br-1", t, s, p), "seq": i} for i, (t, s, p) in enumerate(steps, 1)]
    dev = views.project_ui_manifest(events)["steps"][1]
    assert dev["status"] == "done" and dev["triggered_by"] == "initial"
    assert [(e["id"], e["status"], e["triggered_by"]) for e in dev["entries"]] == [("build-v1", "active", "initial")]
    assert dev["summary"] == "Implemented T1-T2 tests-first"

    more = [("review_failed", "review", {"findings": ["x"]}), ("stage_started", "build", {}),
            ("stage_completed", "build", {"summary": "Fixed review findings"})]
    events += [{**raw_event("br-1", t, s, p), "seq": i} for i, (t, s, p) in enumerate(more, len(events) + 1)]
    dev = views.project_ui_manifest(events)["steps"][1]
    assert [(e["id"], e["status"], e["triggered_by"]) for e in dev["entries"]] == [
        ("build-v1", "superseded", "initial"), ("build-v2", "active", "review_failed#5")]
    assert dev["entries"][0]["superseded_by"] == "review_failed#5"
    assert dev["triggered_by"] == "review_failed#5" and dev["summary"] == "Fixed review findings"


def test_triage_projection_supersedes_the_build_only_when_the_run_moves():
    steps = [("run_started", "intake", {}), ("stage_started", "build", {}),
             ("stage_completed", "build", {"summary": "Built"}), ("stage_started", "quality", {}),
             ("change_requested", "quality", {"text": "Round the corners", "triage": True}),
             ("triage_started", "quality", {"triage_id": "tri-1"})]
    events = [{**raw_event("br-1", t, s, p), "seq": i} for i, (t, s, p) in enumerate(steps, 1)]
    manifest_ = views.project_ui_manifest(events)
    assert manifest_["status"] == "triage" and manifest_["steps"][1]["entries"][0]["status"] == "active"
    assert manifest_["feedback"][0]["text"] == "Round the corners"

    routed = [("feedback_routed", "quality", {"triage_id": "tri-1", "moved_to": "build", "status": "active",
                                              "routed_by": "agent", "routes": [{"source": "change_requested",
                                                                                "back_to": "build",
                                                                                "reason": "Styling only"}]}),
              ("stage_started", "build", {}), ("stage_completed", "build", {"summary": "Rounded"})]
    events += [{**raw_event("br-1", t, s, p), "seq": i} for i, (t, s, p) in enumerate(routed, len(events) + 1)]
    manifest_ = views.project_ui_manifest(events)
    dev = manifest_["steps"][1]
    assert manifest_["status"] == "active"
    assert [(e["status"], e["triggered_by"]) for e in dev["entries"]] == [
        ("superseded", "initial"), ("active", "feedback_routed#7")]
    assert "Triage (agent) routed the feedback: change_requested -> build (Styling only)" in \
        views.synthesize_dev_rationale(events)


def test_triage_and_escalation_status_survive_gate_and_feedback_events():
    def status_after(*steps):
        events = [{**raw_event("br-1", t, "gate_plan", p), "seq": i} for i, (t, p) in enumerate(steps, 1)]
        return views.project_ui_manifest(events)["status"]

    start = [("run_started", {}), ("approval_requested", {}), ("change_requested", {"triage": True}),
             ("triage_started", {"triage_id": "tri-1"})]
    assert status_after(*start) == "triage"
    assert status_after(*start, ("approval_rejected", {"triage": True})) == "triage"
    assert status_after(*start, ("approval_approved", {}), ("approval_requested", {})) == "triage"
    escalated = [*start, ("run_escalated", {"reason": "Stuck"})]
    assert status_after(*escalated, ("change_requested", {"triage": True})) == "escalated"
    assert status_after(*escalated, ("approval_approved", {}), ("stage_started", {})) == "escalated"
    assert status_after(*escalated, ("run_resumed", {"note": "", "status": "triage"})) == "triage"
    assert status_after(*escalated, ("run_resumed", {"note": ""})) == "active"  # events from before the fix
    assert status_after(*escalated, ("feedback_routed", {"status": "escalated", "moved_to": "build"}),
                        ("stage_started", {})) == "escalated"


def test_security_scan_projection():
    blocking = {"scan": "open_source", "severity": "high", "id": "CVE-2026-0001", "package": "lodash",
                "version": "4.17.0", "fixed_version": "4.17.21"}
    steps = [("run_started", "intake", {}), ("stage_started", "quality", {}),
             ("security_baseline_recorded", "quality", {"sha": "abc1234", "counts": {"critical": 1, "high": 0, "medium": 0},
                                                        "artifact_ref": "security-baseline.txt"}),
             ("security_failed", "quality", {"id": "security-v1", "sha": "def5678", "passed": False,
                                             "counts": {"critical": 1, "high": 1, "medium": 0},
                                             "new_counts": {"critical": 0, "high": 1, "medium": 0},
                                             "blocking": [blocking], "failed_rounds": 1,
                                             "scan_durations": {"open_source": 10.0, "code": 25.5},
                                             "timing": {"round": "first", "scan_s": 40.0},
                                             "artifact_refs": ["security-1.txt"]})]
    events = [{**raw_event("br-1", t, s, p), "seq": i} for i, (t, s, p) in enumerate(steps, 1)]
    manifest_ = views.project_ui_manifest(events)
    assert manifest_["security"]["passed"] is False and manifest_["security"]["blocking"] == 1
    assert manifest_["steps"][2]["status"] == "failed"
    assert manifest_["steps"][2]["summary"] == "Security scan: 1 new blocking finding(s)"
    report = views.project_dev_report(events, None)
    assert "## Security scan (KODEM)" in report and "1 critical, 0 high, 0 medium" in report
    assert "| high | open_source | CVE-2026-0001 | lodash@4.17.0 | 4.17.21 |" in report
    assert "[security-1.txt]" in report and "[security-baseline.txt]" in report
    assert "| 1 (first) | `def5678` | failed | - | - | 40.0 | 35.5 | 40.0 |" in report
    assert manifest_["security"]["scan_s"] == 35.5


def test_ui_evidence_in_dev_report():
    evidence = [{"ac_id": "AC-1", "method": "observed", "result": "pass", "source": "preview",
                 "url": "http://localhost:8080/preview/<redacted>/calculator/",
                 "steps": [{"action": "click", "target": "button 7"}, {"action": "click", "target": "button ="}],
                 "expected": "Display shows 7", "observed": "Display shows 7", "console_errors": ["Warn | x"]},
                {"ac_id": "AC-2", "method": "code_read", "result": "pass"}]
    events = [{**raw_event("br-1", "review_passed", "review", {"id": "review-v1", "ui_evidence": evidence}), "seq": 1}]
    report = views.project_dev_report(events, None)
    assert ("| AC-1 | observed | preview | pass | 2 | Display shows 7 | Display shows 7 | Warn \\| x | - |"
            in report)
    assert "| AC-2 | code_read | - | pass | - | - | - | - | - |" in report


def test_local_ui_check_in_dev_report():
    result = {"ac_id": "AC-1", "method": "observed", "result": "fail", "source": "local",
              "url": "http://localhost:8123/", "steps": [{"action": "click", "target": "button Show"}],
              "expected": "Balances shown", "observed": "Blank page", "console_errors": []}
    events = [{**raw_event("br-1", "ui_check_recorded", "build", {
        "id": "ui_check-v1", "sha": "def5678abc", "outcome": "failed", "passed": False,
        "ui_files": ["web/Balance.tsx"], "results": [result]}), "seq": 1}]
    report = views.project_dev_report(events, None)
    assert "## UI check (local, builder)" in report and "Commit `def5678abc`: failed (1 UI file(s))." in report
    assert "| AC-1 | observed | fail | http://localhost:8123/ | 1 | Balances shown | Blank page | - | - |" in report


def test_path_validation_rejects_bad_segments():
    assert repo_slug("https://github.com/org/repo.git") == "org-repo"
    for bad in ("../evil", "a/b", "", "x" * 101, "slug with space"):
        with pytest.raises(HarnessError):
            validate_segment(bad, "repo_slug")


def test_api_views_artifacts_and_reproject(settings, seed_member):
    store = Store(settings.db_path)
    seed_member(store, "asha", "builder")
    seed_member(store, "vik", "viewer")
    store.close()
    asha, vik = {"Authorization": "Bearer brh_asha"}, {"Authorization": "Bearer brh_vik"}
    with TestClient(create_app(settings)) as client:
        res = client.post("/mcp", headers={
            "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
            "Authorization": "Bearer bra_asha"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "start_run", "arguments": {
                "title": "Leave widget", "idea": "Show leave balance", "repo_url": "https://github.com/org/repo"}}})
        run_id = json.loads(res.json()["result"]["content"][0]["text"])["run"]["id"]
        base = f"/api/runs/{run_id}"

        assert client.post(f"{base}/reproject", headers=vik).status_code == 403
        r = client.post(f"{base}/reproject", headers=asha)
        assert r.status_code == 200 and r.json()["flushed"]
        assert sorted(r.json()["views"]) == sorted(["ui_manifest.json", "dev_report.md", "stakeholder_summary.md"])

        r = client.get(f"{base}/views/ui_manifest.json", headers=vik)
        assert r.status_code == 200 and r.json()["run"]["id"] == run_id
        r = client.get(f"{base}/views/dev_report.md?download=1", headers=vik)
        assert r.headers["x-content-type-options"] == "nosniff" and "attachment" in r.headers["content-disposition"]

        assert client.get(f"{base}/views/ui_manifest.json").status_code == 401
        assert client.get("/api/runs/bad.id/views/ui_manifest.json", headers=asha).status_code == 400
        assert client.get(f"{base}/views/notes.txt", headers=asha).status_code == 400
        assert client.get(f"{base}/artifacts/..%2F..%2F..%2Fbuildroom.db", headers=asha).status_code == 400
        assert client.get(f"{base}/artifacts/C:%5Cwindows%5Cwin.ini", headers=asha).status_code == 400
        assert client.get(f"{base}/artifacts/missing.log", headers=asha).status_code == 404
        assert client.get("/api/runs/br-nope/views/ui_manifest.json", headers=asha).status_code == 404

    assert not (settings.workspaces_dir / run_id).exists()
