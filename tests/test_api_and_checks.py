from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness.api import create_app
from harness.checks import digest_output, run_checks, run_command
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
