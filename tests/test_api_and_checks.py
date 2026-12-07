from __future__ import annotations

import asyncio
import email.utils
import json
import subprocess
import sys
import threading
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from harness.api import create_app
from harness.broadcast import EVENTS_TOPIC, Broadcaster, manifest_topic
from harness.checks import digest_output, run_checks, run_command
from harness.http_client import retry_after_seconds
from harness.llm import LLMClient, track_usage
from harness.metrics import METRICS, Metrics
from harness.notify import Notifier
from harness.pipeline import CheckRules
from harness.policy import hash_token, mask_secrets
from harness.repo import detect_profile, sync_workspace
from harness.store import Store

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def client(settings):
    store = Store(settings.db_path)
    store.upsert_member("asha", "builder", hash_token("brh_asha"), hash_token("bra_asha"))
    store.upsert_member("priya", "approver", hash_token("brh_priya"), hash_token("bra_priya"))
    store.close()
    with TestClient(create_app(settings)) as c:
        yield c


def mcp_call(client, token, method, params=None, id_=1):
    body = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}
    res = client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"}, json=body)
    return res


def test_auth_separates_human_and_agent_tokens(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer bra_asha"}).status_code == 401
    me = client.get("/api/me", headers={"Authorization": "Bearer brh_asha"}).json()
    assert me["role"] == "builder"
    assert mcp_call(client, "brh_asha", "tools/list").status_code == 401


def test_mcp_tools_and_start_run(client):
    init = mcp_call(client, "bra_asha", "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
    assert init.status_code == 200, init.text
    tools = mcp_call(client, "bra_asha", "tools/list", id_=2)
    assert tools.status_code == 200, tools.text
    names = {t["name"] for t in tools.json()["result"]["tools"]}
    assert {"start_run", "advance_stage", "run_quality_checks", "assess_scope"} <= names
    assert not any("approve" in n for n in names)

    res = mcp_call(client, "bra_asha", "tools/call", {"name": "start_run", "arguments": {
        "title": "Leave widget", "idea": "Show leave balance", "repo_url": "https://github.com/org/repo"}}, id_=3)
    assert res.status_code == 200, res.text
    result = res.json()["result"]
    assert not result.get("isError"), result
    runs = client.get("/api/runs", headers={"Authorization": "Bearer brh_priya"}).json()
    assert runs[0]["owner"] == "asha"


def test_api_blocks_agent_style_approval_and_logs(client):
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "start_run", "arguments": {
        "title": "Leave widget", "idea": "Show leave balance", "repo_url": "https://github.com/org/repo"}})
    run_id = json.loads(res.json()["result"]["content"][0]["text"])["run"]["id"]
    # A human without the right role is refused with 403
    r = client.post(f"/api/runs/{run_id}/resume", headers={"Authorization": "Bearer brh_asha"}, json={"note": ""})
    assert r.status_code == 400  # not escalated
    stream_events = client.get(f"/api/runs/{run_id}", headers={"Authorization": "Bearer brh_priya"}).json()["events"]
    assert stream_events[0]["type"] == "run_started"


def test_mcp_blocks_tool_outside_its_stage(client):
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "start_run", "arguments": {
        "title": "Leave widget", "idea": "Show leave balance", "repo_url": "https://github.com/org/repo"}})
    run_id = json.loads(res.json()["result"]["content"][0]["text"])["run"]["id"]
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "submit_spec", "arguments": {
        "run_id": run_id, "spec_path": f"specs/{run_id}/spec.md",
        "acceptance_criteria": [{"id": "AC-1", "text": "Balance is shown"}]}}, id_=2)
    result = res.json()["result"]
    assert result["isError"] and "not allowed in stage 'intake'" in result["content"][0]["text"]
    view = client.get(f"/api/runs/{run_id}", headers={"Authorization": "Bearer brh_priya"}).json()
    assert any(e["type"] == "action_blocked" for e in view["events"])
    assert "submit_spec" not in view["policy"]["allowed_tools"]


def test_event_stream_is_pushed_and_loses_nothing_for_a_slow_client():
    async def scenario():
        hub = Broadcaster(heartbeat=5)  # long heartbeat: delivery below must come from the push
        hub.bind(asyncio.get_running_loop())
        log = [{"id": i} for i in range(1, 4)]

        async def read_after(last):
            return [e for e in log if e["id"] > last][:2]

        async def connected():
            return False

        frames = hub.event_stream("asha", read_after, 0, connected, limit=2)
        ids = [int((await anext(frames)).split("\n", 1)[0][4:]) for _ in range(3)]
        assert ids == [1, 2, 3] and hub.subscribers() == 1

        log.extend({"id": i} for i in range(4, 12))  # a burst while the client is not reading
        publisher = threading.Thread(target=hub.publish, args=(EVENTS_TOPIC,))
        publisher.start()
        publisher.join()
        while ids[-1] < 11:
            frame = await asyncio.wait_for(anext(frames), 1)
            ids.append(int(frame.split("\n", 1)[0][4:]))
        await frames.aclose()
        assert ids == list(range(1, 12))
        assert hub.subscribers() == 0

    asyncio.run(scenario())


def test_manifest_stream_sends_snapshot_then_latest_only_with_heartbeat():
    async def scenario():
        hub = Broadcaster(heartbeat=0.05)
        hub.bind(asyncio.get_running_loop())
        state = {"data": '{"seq": 1}', "gone": False}

        async def read():
            return state["data"]

        async def disconnected():
            return state["gone"]

        frames = hub.snapshot_stream(manifest_topic("br-1"), "asha", read, disconnected)
        assert await anext(frames) == 'event: manifest\ndata: {"seq": 1}\n\n'  # snapshot on connect
        assert await anext(frames) == ": keepalive\n\n"
        state["data"] = '{"seq": 2}'
        state["data"] = '{"seq": 3}'
        hub.publish(manifest_topic("br-1"))
        assert await anext(frames) == 'event: manifest\ndata: {"seq": 3}\n\n'  # latest only
        state["gone"] = True
        assert all(f == ": keepalive\n\n" for f in [f async for f in frames])
        assert hub.subscribers() == 0

    asyncio.run(scenario())


def test_live_streams_are_capped_per_member(client):
    hub = client.app.state.broadcaster
    with ExitStack() as stack:
        for _ in range(hub.max_streams_per_member):
            stack.enter_context(hub.subscription(EVENTS_TOPIC, "asha"))
        res = client.get("/api/stream", headers={"Authorization": "Bearer brh_asha"})
        assert res.status_code == 429 and res.headers["Retry-After"] == "10"
    assert hub.subscribers() == 0


def _completion(text: str = "ok") -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def test_llm_retries_only_safe_failures_within_the_deadline():
    seen: list[httpx.Request] = []
    sleeps: list[float] = []

    def llm(handler, **kwargs) -> LLMClient:
        def record(request):
            seen.append(request)
            return handler(request)
        return LLMClient("https://llm.example/v1", "test-key", "m", transport=httpx.MockTransport(record),
                         sleep=sleeps.append, **kwargs)

    replies = iter([httpx.Response(429, headers={"Retry-After": "3600"}), httpx.Response(503), _completion()])
    assert llm(lambda _: next(replies)).complete("s", "u") == "ok"
    assert len(seen) == 3 and sleeps[0] == 20.0  # Retry-After is capped
    assert seen[0].headers["authorization"] == "Bearer test-key"

    def read_timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    for handler, error, calls in [(read_timeout, httpx.ReadTimeout, 1),  # may have been processed
                                  (lambda _: httpx.Response(500), httpx.HTTPStatusError, 1),
                                  (refused, httpx.ConnectError, 3)]:
        seen.clear()
        with pytest.raises(error):
            llm(handler).complete("s", "u")
        assert len(seen) == calls

    seen.clear()
    sleeps.clear()
    with pytest.raises(httpx.HTTPStatusError):
        llm(lambda _: httpx.Response(503, headers={"Retry-After": "15"}), deadline=10).complete("s", "u")
    assert len(seen) == 1 and sleeps == []  # waiting would pass the deadline


def test_retry_after_accepts_http_dates_and_rejects_junk():
    soon = email.utils.format_datetime(datetime.now(UTC) + timedelta(seconds=5), usegmt=True)
    assert 3 <= retry_after_seconds(soon, 20) <= 5
    assert retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT", 20) == 0
    assert retry_after_seconds("3600", 20) == 20
    assert retry_after_seconds("nan", 20) is None and retry_after_seconds("soon", 20) is None


def test_notifier_never_retries_read_timeouts_and_stays_idempotent(engine):
    calls: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(503) if len(calls) == 2 else httpx.Response(200)

    notifier = Notifier(engine.store, "https://hooks.example/teams", "http://localhost:8080",
                        transport=httpx.MockTransport(handler), sleep=sleeps.append)
    notifier.notify(key="k1", run_id="br-1", title="T", text="x")
    assert len(calls) == 1  # Teams may already have posted it
    notifier.notify(key="k1", run_id="br-1", title="T", text="x")
    assert len(calls) == 3 and sleeps and max(sleeps) <= 0.5
    notifier.notify(key="k1", run_id="br-1", title="T", text="x")
    assert len(calls) == 3
    assert [e["type"] for e in engine.store.run_events("br-1")] == ["notification_failed", "notification_sent"]
    notifier.close()


def test_metrics_stay_correct_under_concurrent_updates():
    metrics = Metrics()

    def work():
        for i in range(1000):
            metrics.incr("jobs")
            metrics.observe_ms("job", i % 10)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    snap = metrics.snapshot()
    assert snap["counters"] == {"jobs": 8000}
    assert snap["timers"]["job"] == {"count": 8000, "total_ms": 36000.0, "avg_ms": 4.5, "max_ms": 9.0}


def test_metrics_endpoint_requires_a_token_and_reports_gauges(client):
    assert client.get("/api/metrics").status_code == 401
    res = client.get("/api/metrics", headers={"Authorization": "Bearer brh_asha"})
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"counters", "timers", "gauges"}
    assert set(body["gauges"]) == {"stream_subscribers", "projector_tracked_runs", "event_cache_runs",
                                   "event_cache_events"}
    assert not [name for name in body["counters"] if "br-" in name]  # no run ids as labels


def test_llm_token_usage_is_recorded_and_missing_usage_is_tolerated():
    replies = iter([httpx.Response(200, json={"choices": [{"message": {"content": "a"}}],
                                              "usage": {"prompt_tokens": 11, "completion_tokens": 7}}),
                    _completion("b")])
    llm = LLMClient("https://llm.example/v1", None, "m", transport=httpx.MockTransport(lambda _: next(replies)))
    before = METRICS.counter("llm.prompt_tokens"), METRICS.counter("llm.calls")
    with track_usage() as usage:
        assert llm.complete("s", "u") == "a"
        assert llm.complete("s", "u") == "b"  # this server omits usage
    assert usage == {"calls": 2, "prompt_tokens": 11, "completion_tokens": 7}
    assert (METRICS.counter("llm.prompt_tokens") - before[0], METRICS.counter("llm.calls") - before[1]) == (11, 2)
    llm.close()


def test_detect_profile_node(tmp_path: Path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "tsc", "test": "jest", "lint": "eslint ."}}))
    (tmp_path / "package-lock.json").write_text("{}")
    (tmp_path / "src").mkdir()
    profile = detect_profile(tmp_path)
    assert profile["stack"] == ["node"]
    assert profile["install"] == ["npm", "ci"]
    assert profile["commands"]["test"] == ["npm", "test"]
    assert profile["top_level_dirs"] == ["src"]
    assert profile["spec_kit"]["initialized"] is False


def test_command_allowlist_and_masking(tmp_path: Path):
    blocked = run_command("x", ["powershell", "-c", "echo hi"], tmp_path, 10, [])
    assert blocked["status"] == "error" and "allowed" in blocked["output"]
    assert "ghp_" not in mask_secrets("token ghp_abcdefghijklmnopqrstuvwxyz123456")
    assert "s3cret-value" not in mask_secrets("x s3cret-value y", ["s3cret-value"])


def test_digest_output_keeps_errors_and_tail():
    assert digest_output("short output", 500) == "short output"
    lines = [f"compiling module {i}" for i in range(500)]
    lines[10] = "src/a.ts(3,1): error TS2304: Cannot find name 'x'."
    lines[-1] = "Tests: 1 failed, 9 passed"
    digest = digest_output("\n".join(lines), 600)
    assert len(digest) <= 600
    assert "error TS2304" in digest and "Tests: 1 failed, 9 passed" in digest
    assert "compiling module 200" not in digest


def test_mcp_get_run_detail_levels(client):
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "start_run", "arguments": {
        "title": "Leave widget", "idea": "Show leave balance", "repo_url": "https://github.com/org/repo"}})
    run_id = json.loads(res.json()["result"]["content"][0]["text"])["run"]["id"]
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "get_run", "arguments": {"run_id": run_id}}, id_=2)
    view = json.loads(res.json()["result"]["content"][0]["text"])
    assert view["context"] == {"idea": "Show leave balance"} and "approvals" not in view
    assert "get_run" in view["policy"]["allowed_tools"]
    run = client.get(f"/api/runs/{run_id}", headers={"Authorization": "Bearer brh_priya"}).json()["run"]
    usage = run["data"]["usage"]["intake"]
    assert usage["calls"] == 1 and usage["response_chars"] > 0


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_checks_run_on_pushed_commit(tmp_path: Path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "user.email", "t@example.com")
    _git(origin, "config", "user.name", "t")
    (origin / "ok.py").write_text("print('ok')\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "init")
    _git(origin, "checkout", "-qb", "buildroom/br-1-x")
    (origin / "fail.py").write_text("raise SystemExit(1)\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "feature")
    sha = _git(origin, "rev-parse", "HEAD")

    dest = tmp_path / "ws"
    checked_out = sync_workspace(str(origin), dest, "buildroom/br-1-x", None, sha)
    assert checked_out == sha

    py = sys.executable
    profile = {"install": None, "commands": {"build": [py, "ok.py"], "test": [py, "fail.py"]}}
    outcome = run_checks(dest, profile, CheckRules(optional=[]), [])
    assert not outcome["passed"]
    assert {r["name"]: r["status"] for r in outcome["results"]} == {"build": "passed", "test": "failed"}

    # A commit that is not on the run's branch is refused.
    _git(origin, "checkout", "-qb", "other", "main")
    (origin / "other.py").write_text("print('other')\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "other")
    other_sha = _git(origin, "rev-parse", "HEAD")
    _git(dest, "fetch", "-q", "origin", "other")
    with pytest.raises(Exception, match="not on branch"):
        sync_workspace(str(origin), dest, "buildroom/br-1-x", None, other_sha)
