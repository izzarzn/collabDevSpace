"""Repository Knowledge Graph integration: graph-first feature context for the Repo Scout, verified against the
source, with fallback to search, reuse in later stages and metrics."""
from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient

import harness.mcp_server as mcp_server
from harness.api import create_app
from harness.config import _command
from harness.graph_context import GraphStale, SourceCheck, retrieve, verify
from harness.metrics import METRICS
from harness.policy import Member, hash_token
from harness.store import Store

PY = sys.executable
FAKE_KG = str(Path(__file__).with_name("fake_kg_server.py"))
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
SPEC_KIT = {"initialized": True, "constitution": True, "agents_md": True,
            "commands": ["analyze", "clarify", "implement", "plan", "specify", "tasks"]}
IDEA = "Show the leave balance on the home page"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(root: Path) -> Path:
    origin = root / "origin"
    for rel, body in {
        "AGENTS.md": "Use snake_case.\n",
        "src/balance.py": "def get_balance(user):\n    return load_ledger(user)\n",
        "src/ledger.py": "def load_ledger(user):\n    return 0\n",
        "tests/test_balance.py": "def test_balance():\n    assert get_balance('u') == 0\n",
    }.items():
        (origin / rel).parent.mkdir(parents=True, exist_ok=True)
        (origin / rel).write_text(body)
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "user.email", "t@example.com")
    git(origin, "config", "user.name", "t")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "init")
    return origin


def client_for(settings, monkeypatch, kg_command: tuple[str, ...] = ()) -> TestClient:
    def fake_profile(path: Path) -> dict:
        return {"stack": ["python"], "install": None, "lockfile": None, "commands": {"test": [PY, "-c", "pass"]},
                "top_level_dirs": ["src", "tests"], "convention_files": ["AGENTS.md"], "spec_kit": SPEC_KIT}

    monkeypatch.setattr(mcp_server, "detect_profile", fake_profile)
    settings = dataclasses.replace(settings, kg_command=kg_command, kg_timeout_seconds=60)
    store = Store(settings.db_path)
    store.upsert_member("asha", "builder", hash_token("bra_asha"), "asha@example.com")
    store.create_session(hash_token("brh_asha"), "asha", "9999-12-31T00:00:00.000+00:00")
    store.close()
    return TestClient(create_app(settings))


def raw_call(client: TestClient, tool: str, **arguments) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    return client.post("/mcp", headers={**HEADERS, "Authorization": "Bearer bra_asha"}, json=body).json()["result"]


def call(client: TestClient, tool: str, **arguments) -> dict:
    result = raw_call(client, tool, **arguments)
    text = result["content"][0]["text"]
    assert not result.get("isError"), text
    return json.loads(text)


def scanned_run(client: TestClient, origin: Path, idea: str = IDEA) -> str:
    run = call(client, "start_run", title="Leave balance", idea=idea, repo_url=str(origin))["run"]
    call(client, "advance_stage", run_id=run["id"], from_stage="intake")
    call(client, "scan_repo", run_id=run["id"])
    return run["id"]


def agent(engine) -> Member:
    return Member(name="asha", role="builder", permissions=frozenset(engine.pipeline.permissions("builder"))
                  - {"approve_gate", "approve_release"}, kind="agent")


def events(engine, run_id: str, kind: str) -> list[dict]:
    return [e["payload"] for e in engine.store.run_events(run_id) if e["type"] == kind]


# --------------------------------------------------------------- verification
def test_verify_keeps_only_files_and_symbols_that_exist_in_the_source(tmp_path):
    origin = make_repo(tmp_path)
    raw = {"files": [
        {"file": "src/balance.py", "symbols": [
            {"name": "get_balance", "kind": "function", "lines": "1-2", "signature": "def get_balance(user):"},
            {"name": "ghost", "kind": "function", "lines": "1-1"},
            {"name": "get_balance", "kind": "function", "lines": "90-91"}]},
        {"file": "../origin/src/balance.py", "symbols": []},
        {"file": "C:/Windows/win.ini", "symbols": []},
        {"file": ".git/config", "symbols": []},
        {"file": "src/missing.py", "symbols": [{"name": "x", "kind": "function", "lines": "1-1"}]}],
        "tests": [{"name": "test_balance", "file": "tests/test_balance.py", "lines": "1-2"},
                  {"name": "test_gone", "file": "tests/test_balance.py", "lines": "1-2"}]}
    context, counts = verify(raw, SourceCheck(origin))
    assert [f["file"] for f in context["files"]] == ["src/balance.py"]
    assert context["files"][0]["symbols"] == [{"name": "get_balance", "kind": "function", "lines": "1-2",
                                               "signature": "def get_balance(user):"}]
    assert [t["name"] for t in context["tests"]] == ["test_balance"]
    assert counts == {"files_discovered": 5, "files_verified": 1, "symbols_discovered": 3, "symbols_verified": 1}


class FakeClient:
    def __init__(self, answers: dict[str, dict]):
        self.answers, self.calls = answers, []

    @asynccontextmanager
    async def session(self, workspace, db):
        async def call(tool, arguments):
            self.calls.append(tool)
            return self.answers.get(tool, {"found": False})
        yield call


def test_retrieve_treats_a_graph_at_another_commit_as_stale(tmp_path):
    origin = make_repo(tmp_path)
    sha = git(origin, "rev-parse", "HEAD")
    client = FakeClient({"get_index_status": {"indexed": True, "last_indexed_commit": "f" * 40, "up_to_date": True}})
    with pytest.raises(GraphStale, match="is at commit fffffff"):
        anyio.run(retrieve, client, origin, tmp_path / "kg.db", sha, IDEA)
    assert client.calls == ["get_index_status"]  # no retrieval from a stale graph


def test_retrieve_treats_mostly_wrong_symbols_as_stale(tmp_path):
    origin = make_repo(tmp_path)
    sha = git(origin, "rev-parse", "HEAD")
    wrong = [{"name": n, "kind": "function", "lines": "1-1"} for n in ("old_a", "old_b", "old_c")]
    client = FakeClient({"get_index_status": {"indexed": True, "last_indexed_commit": sha, "up_to_date": True},
                         "retrieve_feature_context": {"files": [{"file": "src/balance.py", "symbols": wrong}]}})
    with pytest.raises(GraphStale, match="only 0 of 3"):
        anyio.run(retrieve, client, origin, tmp_path / "kg.db", sha, IDEA)


def test_kg_command_accepts_a_json_array_or_a_shell_string():
    assert _command('["uv", "run", "--directory", "C:/a b/kg", "repo-kg-mcp"]') == \
        ("uv", "run", "--directory", "C:/a b/kg", "repo-kg-mcp")
    assert _command("repo-kg-mcp --refresh-seconds 5") == ("repo-kg-mcp", "--refresh-seconds", "5")
    assert _command("") == ()
    with pytest.raises(ValueError):
        _command('["uv", 3]')


# ------------------------------------------------------- MCP tools, end to end
def test_graph_context_is_verified_confirmed_and_served_to_later_stages(settings, tmp_path, monkeypatch):
    origin = make_repo(tmp_path)
    with client_for(settings, monkeypatch, (PY, FAKE_KG)) as client:
        engine = client.app.state.engine
        run_id = scanned_run(client, origin)
        assert "retrieve_feature_context" in call(client, "get_run", run_id=run_id)["next_step"]
        sessions = METRICS.snapshot()["timers"].get("graph.session", {}).get("count", 0)

        found = call(client, "retrieve_feature_context", run_id=run_id)
        assert found["graph"]["status"] == "ok" and found["graph"]["latency_ms"] > 0
        context = found["feature_context"]
        files = {f["file"]: f for f in context["files"]}
        assert set(files) == {"src/balance.py", "tests/test_balance.py"}  # no ../outside.py, no missing file
        assert [s["name"] for s in files["src/balance.py"]["symbols"]] == ["get_balance"]  # ghost dropped
        assert context["tests"] == [{"name": "test_balance", "file": "tests/test_balance.py", "lines": "1-2",
                                     "evidence": "direct"}]
        link = context["links"][0]
        assert link["symbol"] == "get_balance" and [d["name"] for d in link["depends_on"]] == ["load_ledger"]
        assert link["called_by"][0]["name"] == "test_balance"
        assert "open only these files" in found["next_step"].lower()
        timers = METRICS.snapshot()["timers"]
        assert timers["graph.session"]["count"] == sessions + 1
        assert timers["graph.mcp.retrieve_feature_context"]["count"] >= 1

        # Asking again in the same run reuses the answer without starting the graph server.
        again = call(client, "retrieve_feature_context", run_id=run_id)
        assert again["graph"]["status"] == "reused" and again["feature_context"] == context
        assert METRICS.snapshot()["timers"]["graph.session"]["count"] == sessions + 1

        saved = call(client, "save_feature_context", run_id=run_id,
                     relevant_files=[{"path": "src/balance.py", "why": "renders the balance"},
                                     {"path": "tests/test_balance.py"},
                                     {"path": "src\\ledger.py", "why": "data source, found by search"}],
                     inspected_files=["src/balance.py", "tests/test_balance.py", "src/ledger.py"],
                     notes="Balance is computed from the ledger.")
        assert saved["source"] == "mixed" and saved["files"] == 3
        stored = engine.store.get_run(run_id)["data"]["feature_context"]
        assert stored["files"][0]["why"] == ["renders the balance", "name matches 'balance'"]
        assert stored["files"][2] == {"file": "src/ledger.py", "source": "search",
                                      "why": ["data source, found by search"]}
        assert stored["metrics"]["files_discovered"] == 4 and stored["metrics"]["files_inspected"] == 3
        recorded = events(engine, run_id, "feature_context_recorded")[-1]
        assert recorded["source"] == "mixed" and recorded["graph_status"] == "ok"
        assert events(engine, run_id, "feature_context_retrieved")[0]["status"] == "ok"

        call(client, "save_conventions", run_id=run_id, summary="snake_case")
        call(client, "advance_stage", run_id=run_id, from_stage="repo_scan")
        assert events(engine, run_id, "stage_completed")[-1]["feature_context_source"] == "mixed"
        assert METRICS.snapshot()["timers"]["repo_scan.with_graph"]["count"] >= 1

        view = call(client, "get_run", run_id=run_id)
        served = view["context"]["feature_context"]
        assert [f["file"] for f in served["files"]] == ["src/balance.py", "tests/test_balance.py", "src/ledger.py"]
        assert "metrics" not in served and "feature_context lists" in view["next_step"]

        # The graph tools belong to the repo scan only.
        blocked = raw_call(client, "retrieve_feature_context", run_id=run_id)
        assert blocked.get("isError") and "not allowed" in blocked["content"][0]["text"]

        with_context = METRICS.counter("feature_context.stage_with_context")
        engine.assess(agent(engine), run_id, {k: True for k in ("who", "what", "where", "data", "rules", "done",
                                                                "size")}, [])
        engine.advance(agent(engine), run_id, "scope")
        assert METRICS.counter("feature_context.stage_with_context") == with_context + 1
        assert engine.store.get_run(run_id)["data"]["context_reuse"] == {"stages": 1, "with_context": 1}
        assert events(engine, run_id, "stage_completed")[-1]["feature_context_used"] is True
        gauges = client.get("/api/metrics", headers={"Authorization": "Bearer brh_asha"}).json()["gauges"]
        assert 0 < gauges["context_reuse_rate"] <= 1

        # A new run with the same idea on the same commit reuses the confirmed context from the cache.
        second = scanned_run(client, origin)
        cached = call(client, "retrieve_feature_context", run_id=second)
        assert cached["graph"] == {"status": "cache", "reused_from": run_id}
        assert [f["file"] for f in cached["feature_context"]["files"]] == [f["file"] for f in served["files"]]
        assert METRICS.snapshot()["timers"]["graph.session"]["count"] == sessions + 1
        call(client, "save_feature_context", run_id=second, relevant_files=[{"path": "src/balance.py"}],
             inspected_files=[])
        assert engine.store.get_run(second)["data"]["feature_context"]["source"] == "cache"


@pytest.mark.parametrize(("command", "status"), [((), "disabled"), ((PY, FAKE_KG, "--mode", "stale"), "stale"),
                                                 ((PY, FAKE_KG, "--mode", "error"), "unavailable")])
def test_without_a_usable_graph_the_scout_falls_back_to_search(settings, tmp_path, monkeypatch, command, status):
    origin = make_repo(tmp_path)
    with client_for(settings, monkeypatch, command) as client:
        engine = client.app.state.engine
        run_id = scanned_run(client, origin)
        found = call(client, "retrieve_feature_context", run_id=run_id)
        assert found["graph"]["status"] == status and found["feature_context"] is None
        assert "search as before" in found["next_step"]

        saved = call(client, "save_feature_context", run_id=run_id, relevant_files=[{"path": "src/balance.py"}],
                     inspected_files=["src/balance.py", "src/ledger.py"])
        assert saved["source"] == "search"
        context = engine.store.get_run(run_id)["data"]["feature_context"]
        assert context["metrics"]["graph_status"] == status and context["metrics"]["files_inspected"] == 2
        call(client, "save_conventions", run_id=run_id, summary="snake_case")
        call(client, "advance_stage", run_id=run_id, from_stage="repo_scan")  # the stage never depends on the graph
        assert METRICS.snapshot()["timers"]["repo_scan.without_graph"]["count"] >= 1


def test_save_feature_context_only_accepts_files_in_the_scanned_repo(settings, tmp_path, monkeypatch):
    origin = make_repo(tmp_path)
    with client_for(settings, monkeypatch) as client:
        engine = client.app.state.engine
        run_id = scanned_run(client, origin)
        for path in ("../secrets.txt", "C:/Windows/win.ini", "src/nope.py", "src", ".git/config"):
            result = raw_call(client, "save_feature_context", run_id=run_id, relevant_files=[{"path": path}],
                              inspected_files=[])
            assert result.get("isError"), path
            if engine.store.get_run(run_id)["status"] != "active":
                break
        assert "feature_context" not in engine.store.get_run(run_id)["data"]


def test_stages_without_a_feature_context_count_against_the_reuse_rate(settings, tmp_path, monkeypatch):
    origin = make_repo(tmp_path)
    with client_for(settings, monkeypatch) as client:
        engine = client.app.state.engine
        run_id = scanned_run(client, origin)
        call(client, "save_conventions", run_id=run_id, summary="snake_case")
        call(client, "advance_stage", run_id=run_id, from_stage="repo_scan")  # old flow: still allowed
        assert events(engine, run_id, "stage_completed")[-1]["feature_context_source"] == "none"
        assert "feature_context" not in call(client, "get_run", run_id=run_id)["context"]
        without = METRICS.counter("feature_context.stage_without_context")
        engine.assess(agent(engine), run_id, {k: True for k in ("who", "what", "where", "data", "rules", "done",
                                                                "size")}, [])
        engine.advance(agent(engine), run_id, "scope")
        assert METRICS.counter("feature_context.stage_without_context") == without + 1
        assert engine.store.get_run(run_id)["data"]["context_reuse"] == {"stages": 1, "with_context": 0}
