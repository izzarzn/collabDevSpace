from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient
from test_api_and_checks import mcp_call
from test_workflow import route, to_gate_plan

from harness import views
from harness.api import create_app
from harness.config import ROOT_DIR
from harness.pipeline import load_pipeline
from harness.store import Store

REPO = "https://github.com/org/repo"


@pytest.fixture
def client(settings, seed_member):
    store = Store(settings.db_path)
    seed_member(store, "asha", "builder")
    seed_member(store, "priya", "builder")
    store.close()
    with TestClient(create_app(settings)) as c:
        yield c


def call(client, token, name, **arguments):
    res = mcp_call(client, token, "tools/call", {"name": name, "arguments": arguments})
    result = res.json()["result"]
    assert not result.get("isError"), result
    structured = result.get("structuredContent")
    if structured is not None and set(structured) == {"result"}:  # list results are wrapped
        return structured["result"]
    return json.loads(result["content"][0]["text"])


def wait(client, token="bra_asha", **arguments):
    return call(client, token, "wait_for_work", timeout_seconds=arguments.pop("timeout_seconds", 1), **arguments)


def new_run(engine, member, title="Leave widget"):
    return engine.start_run(member, title, "Show leave balance", REPO)["id"]


def set_status(engine, run_id, status):
    with engine.store.tx() as conn:
        run = engine.store.get_run(run_id, conn)
        run["status"] = status
        engine.store.update_run(conn, run)


def test_returns_oldest_active_run_of_the_caller_only(client, engine, people):
    priya_run = new_run(engine, people["priya"], "Priya build")
    first = new_run(engine, people["asha_agent"], "First")
    second = new_run(engine, people["asha_agent"], "Second")

    res = wait(client)
    assert res["run"]["id"] == first and res["run"]["owner"] == "asha" and res["queued"] == 1
    assert "get_run" in res["next_step"]
    assert wait(client, skip_run_ids=[first])["run"]["id"] == second
    assert wait(client, "bra_priya")["run"]["id"] == priya_run


def test_completed_escalated_and_waiting_runs_are_not_returned(client, engine, people):
    done = new_run(engine, people["asha_agent"], "Done")
    set_status(engine, done, "completed")
    stuck = new_run(engine, people["asha_agent"], "Stuck")
    engine.escalate(people["asha"], stuck, "Tests keep failing")
    gated = new_run(engine, people["asha_agent"], "Gated")
    to_gate_plan(engine, people, gated)

    res = wait(client)
    assert res["run"] is None and res["queued"] == 0
    assert res["waiting_approval"] == [gated]
    assert "wait_for_work again" in res["next_step"]


def test_runs_come_back_after_approval_or_resume(client, engine, people):
    gated = new_run(engine, people["asha_agent"], "Gated")
    to_gate_plan(engine, people, gated)
    stuck = new_run(engine, people["asha_agent"], "Stuck")
    engine.escalate(people["asha"], stuck, "Needs help")
    assert wait(client)["run"] is None

    engine.decide(people["asha"], engine.store.pending_approval(gated)["id"], "approve")
    res = wait(client)
    assert res["run"]["id"] == gated and res["run"]["current_stage"] == "build" and res["waiting_approval"] == []

    engine.resume(people["asha"], stuck)
    assert wait(client, skip_run_ids=[gated])["run"]["id"] == stuck


def test_scope_clarifications_endpoint_records_answers_and_resumes(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    with engine.store.tx() as conn:
        run = engine.store.get_run(run_id, conn)
        run["current_stage"] = "scope"
        run["data"]["scope"] = {
            "rounds_used": 1,
            "decision": "ask",
            "open_questions": [{
                "id": "calculator-what",
                "text": "Which operations?",
                "checklist_item": "what",
                "options": ["Basic arithmetic", "Scientific operations"],
                "recommended": "Basic arithmetic",
            }],
            "answers": [],
            "assumptions": [],
        }
        engine.store.update_run(conn, run)
    engine.escalate(people["asha"], run_id, "Clarification needed")

    res = client.post(
        f"/api/runs/{run_id}/clarifications",
        headers={"Authorization": "Bearer brh_asha"},
        json={"answers": [{"question_id": "calculator-what", "answer": "Basic arithmetic"}]},
    )
    assert res.status_code == 200, res.text
    run = engine.store.get_run(run_id)
    assert run["status"] == "active"
    assert run["data"]["scope"]["answers"] == [
        {"question_id": "calculator-what", "answer": "Basic arithmetic"}
    ]


def test_run_with_open_scope_questions_waits_for_answers(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    with engine.store.tx() as conn:
        run = engine.store.get_run(run_id, conn)
        run["current_stage"] = "scope"
        run["data"]["scope"] = {
            "rounds_used": 1, "decision": "ask", "answers": [], "assumptions": [],
            "open_questions": [{"id": "q1", "text": "Which operations?", "checklist_item": "what",
                                "options": ["Basic", "Scientific"], "recommended": "Basic"}],
        }
        engine.store.update_run(conn, run)

    res = wait(client)
    assert res["run"] is None and res["waiting_answers"] == [run_id]

    answered = client.post(f"/api/runs/{run_id}/clarifications", headers={"Authorization": "Bearer brh_asha"},
                           json={"answers": [{"question_id": "q1", "answer": "Basic"}]})
    assert answered.status_code == 200, answered.text
    res = wait(client)
    assert res["run"]["id"] == run_id and res["waiting_answers"] == []


def test_rejected_gate_returns_the_run_for_triage_then_at_the_earlier_stage(client, engine, people):
    gated = new_run(engine, people["asha_agent"])
    to_gate_plan(engine, people, gated)
    engine.decide(people["asha"], engine.store.pending_approval(gated)["id"], "reject", "Split T2")
    res = wait(client)
    assert res["run"]["id"] == gated and res["run"]["status"] == "triage"
    route(engine, people["asha_agent"], gated, "tasks")
    res = wait(client)
    assert res["run"]["id"] == gated and res["run"]["current_stage"] == "plan"


def test_times_out_without_work_and_is_bounded(client):
    started = time.monotonic()
    res = wait(client, timeout_seconds=1)
    assert res["run"] is None and 0.9 <= time.monotonic() - started < 5
    started = time.monotonic()
    assert wait(client, timeout_seconds=-10)["run"] is None  # clamped to the 1 s minimum
    assert time.monotonic() - started < 5


def test_wakes_up_when_a_run_is_started_during_the_wait(client, engine, people):
    created: list[str] = []
    timer = threading.Timer(1.0, lambda: created.append(new_run(engine, people["asha_agent"])))
    timer.start()
    try:
        started = time.monotonic()
        res = wait(client, timeout_seconds=20)
    finally:
        timer.join()
    assert res["run"]["id"] == created[0]
    assert time.monotonic() - started < 10


def test_restart_rediscovers_existing_backlog_without_a_cursor(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    assert wait(client)["run"]["id"] == run_id
    assert wait(client)["run"]["id"] == run_id  # a fresh watcher sees the same active run


def test_wait_for_work_needs_an_agent_token(client):
    res = mcp_call(client, "brh_asha", "tools/call", {"name": "wait_for_work", "arguments": {}})
    assert res.status_code == 401


def test_owner_is_filtered_before_the_limit(engine, people):
    mine = new_run(engine, people["asha_agent"])
    for i in range(3):
        new_run(engine, people["priya"], f"Priya {i}")
    assert [r["id"] for r in engine.store.list_runs(limit=1, owner="asha")] == [mine]
    assert [r["id"] for r in engine.store.owner_runs_in_status("asha", ("active",), limit=1)] == [mine]


def test_list_runs_only_mine_is_filtered_by_owner(client, engine, people):
    mine = new_run(engine, people["asha_agent"])
    new_run(engine, people["priya"], "Priya build")
    assert [r["id"] for r in call(client, "bra_asha", "list_runs")] == [mine]
    assert len(call(client, "bra_asha", "list_runs", only_mine=False)) == 2


def test_wait_for_work_is_always_allowed_and_unmetered():
    pipeline = load_pipeline(ROOT_DIR / "pipeline.yaml")
    assert "wait_for_work" in pipeline.policies.always_allowed_tools
    assert "wait_for_work" in pipeline.policies.unmetered_tools
    for stage in pipeline.stages:
        assert "wait_for_work" in pipeline.allowed_tools(stage.id)


def test_conductor_describes_watch_mode():
    text = (ROOT_DIR / ".github" / "agents" / "conductor.agent.md").read_text(encoding="utf-8")
    watch = text[text.index("## Watch mode"):text.index("## Rules")]
    for phrase in ("wait_for_work", "one run at a time", "waiting_approval", "escalated", "completed",
                   "waiting_answers", "one watch chat per person", "cancelled", "triage"):
        assert phrase in watch


# ------------------------------------------------------------- terminate a build
def test_terminated_runs_are_never_picked_up(client, engine, people):
    active = new_run(engine, people["asha_agent"], "Active")
    gated = new_run(engine, people["asha_agent"], "Gated")
    to_gate_plan(engine, people, gated)
    assert wait(client)["run"]["id"] == active

    for run_id in (active, gated):
        res = client.post(f"/api/runs/{run_id}/cancel", headers={"Authorization": "Bearer brh_asha"},
                          json={"reason": "Not needed"})
        assert res.status_code == 200 and res.json()["status"] == "cancelled"
    res = wait(client)
    assert res["run"] is None and res["waiting_approval"] == []


def test_terminate_endpoint_checks_owner_token_and_input(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    url = f"/api/runs/{run_id}/cancel"
    assert client.post(url, json={}).status_code == 401
    assert client.post(url, headers={"Authorization": "Bearer bra_asha"}, json={}).status_code == 401
    assert client.post(url, headers={"Authorization": "Bearer brh_priya"}, json={}).status_code == 403
    too_long = client.post(url, headers={"Authorization": "Bearer brh_asha"}, json={"reason": "x" * 1001})
    assert too_long.status_code == 422
    assert client.post("/api/runs/br-missing/cancel", headers={"Authorization": "Bearer brh_asha"},
                       json={}).status_code == 400
    assert engine.store.get_run(run_id)["status"] == "active"

    assert client.post(url, headers={"Authorization": "Bearer brh_asha"}, json={}).status_code == 200
    again = client.post(url, headers={"Authorization": "Bearer brh_asha"}, json={})
    assert again.status_code == 400 and "already cancelled" in again.json()["error"]
    view = client.get(f"/api/runs/{run_id}", headers={"Authorization": "Bearer brh_priya"}).json()
    assert view["run"]["status"] == "cancelled" and view["events"][-1]["type"] == "run_cancelled"


def test_agent_tools_stop_on_a_terminated_run(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    engine.cancel(people["asha"], run_id)
    status = call(client, "bra_asha", "get_run", run_id=run_id, detail="status")
    assert status["run"]["status"] == "cancelled" and "terminated" in status["next_step"]
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "advance_stage", "arguments": {
        "run_id": run_id, "from_stage": "intake"}})
    result = res.json()["result"]
    assert result["isError"] and "terminated" in result["content"][0]["text"]


def test_reports_show_a_terminated_build():
    events = [
        {"seq": 1, "run_id": "br-1", "type": "run_started", "stage": "intake", "actor": "asha",
         "payload": {"title": "Leave widget", "branch": "buildroom/br-1-x"}},
        {"seq": 2, "run_id": "br-1", "type": "stage_started", "stage": "repo_scan", "actor": "asha", "payload": {}},
        {"seq": 3, "run_id": "br-1", "type": "run_cancelled", "stage": "repo_scan", "actor": "asha",
         "payload": {"reason": "Duplicate of another build"}},
    ]
    manifest = views.project_ui_manifest(events)
    assert manifest["status"] == "cancelled"
    assert manifest["steps"][0]["status"] == "cancelled"
    assert "Terminated by asha: Duplicate of another build" in views.synthesize_dev_rationale(events)
    assert "Status: cancelled" in views.project_dev_report(events, None)
    assert "terminated the build" in views.project_stakeholder_summary(manifest, "")


# ------------------------------------------------------------- pause a build
def test_paused_runs_are_skipped_until_resumed_with_their_previous_status(client, engine, people):
    active = new_run(engine, people["asha_agent"], "Active")
    gated = new_run(engine, people["asha_agent"], "Gated")
    to_gate_plan(engine, people, gated)
    owner = {"Authorization": "Bearer brh_asha"}
    for run_id in (active, gated):
        res = client.post(f"/api/runs/{run_id}/pause", headers=owner)
        assert res.status_code == 200 and res.json()["status"] == "paused"
    res = wait(client)
    assert res["run"] is None and res["waiting_approval"] == []

    approval = engine.store.pending_approval(gated)["id"]
    with pytest.raises(Exception, match="paused"):
        engine.decide(people["asha"], approval, "approve")
    status = call(client, "bra_asha", "get_run", run_id=active, detail="status")
    assert "paused" in status["next_step"]

    res = client.post(f"/api/runs/{gated}/unpause", headers=owner, json={"note": "Back from leave"})
    assert res.status_code == 200 and res.json()["status"] == "waiting_approval"
    assert client.post(f"/api/runs/{active}/unpause", headers=owner, json={}).json()["status"] == "active"
    assert wait(client)["run"]["id"] == active
    view = client.get(f"/api/runs/{gated}", headers=owner).json()
    assert view["events"][-1]["type"] == "run_unpaused" and view["events"][-1]["payload"]["note"] == "Back from leave"


def test_pause_endpoints_check_owner_and_state(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    assert client.post(f"/api/runs/{run_id}/pause", headers={"Authorization": "Bearer brh_priya"}).status_code == 403
    unpause = client.post(f"/api/runs/{run_id}/unpause", headers={"Authorization": "Bearer brh_asha"}, json={})
    assert unpause.status_code == 400
    engine.cancel(people["asha"], run_id)
    assert client.post(f"/api/runs/{run_id}/pause", headers={"Authorization": "Bearer brh_asha"}).status_code == 400


def test_triage_runs_can_be_paused_and_only_the_triage_agent_routes_them(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "reject", "Split T2")
    owner = {"Authorization": "Bearer brh_asha"}
    assert client.post(f"/api/runs/{run_id}/pause", headers=owner).json()["status"] == "paused"
    assert wait(client)["run"] is None
    assert client.post(f"/api/runs/{run_id}/unpause", headers=owner, json={}).json()["status"] == "triage"
    assert wait(client)["run"]["id"] == run_id

    body = {"routes": [{"item_id": 1, "level": "tasks", "reason": "Only the tasks change"}]}
    res = client.post(f"/api/runs/{run_id}/triage/tri-1/routes", headers=owner, json=body)
    assert res.status_code in (404, 405)
    assert engine.store.get_run(run_id)["status"] == "triage"


def test_agent_tools_respect_paused_and_terminated_runs(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    engine.advance(people["asha_agent"], run_id, "intake")
    engine.pause(people["asha"], run_id)
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "scan_repo", "arguments": {"run_id": run_id}})
    result = res.json()["result"]
    assert result["isError"] and "paused" in result["content"][0]["text"]
    assert not (engine.settings.workspaces_dir / run_id).exists()
    assert call(client, "bra_asha", "escalate", run_id=run_id, reason="Stuck").startswith("Not escalated")

    engine.cancel(people["asha"], run_id)
    res = mcp_call(client, "bra_asha", "tools/call", {"name": "log_progress",
                                                      "arguments": {"run_id": run_id, "message": "Still here"}})
    assert res.json()["result"]["isError"]


def test_clarifications_wait_for_feedback_in_triage(client, engine, people):
    run_id = new_run(engine, people["asha_agent"])
    with engine.store.tx() as conn:
        run = engine.store.get_run(run_id, conn)
        run.update(current_stage="scope", status="escalated")
        run["data"]["scope"] = {"rounds_used": 1, "decision": "ask", "answers": [], "assumptions": [],
                                "open_questions": [{"id": "q1", "text": "Which?", "checklist_item": "what",
                                                    "options": ["Basic", "Scientific"], "recommended": "Basic"}]}
        run["data"]["triages"] = [{"id": "tri-1", "status": "pending", "items": [], "resume_status": "active",
                                   "started_at": "2026-01-01T00:00:00+00:00"}]
        engine.store.update_run(conn, run)
    res = client.post(f"/api/runs/{run_id}/clarifications", headers={"Authorization": "Bearer brh_asha"},
                      json={"answers": [{"question_id": "q1", "answer": "Basic"}]})
    assert res.status_code == 400 and "triage" in res.json()["error"]
    assert engine.store.get_run(run_id)["status"] == "escalated"


def test_reports_show_a_paused_build():
    events = [
        {"seq": 1, "run_id": "br-1", "type": "run_started", "stage": "intake", "actor": "asha",
         "payload": {"title": "Leave widget", "branch": "buildroom/br-1-x"}},
        {"seq": 2, "run_id": "br-1", "type": "run_paused", "stage": "intake", "actor": "asha", "payload": {}},
    ]
    manifest = views.project_ui_manifest(events)
    assert manifest["status"] == "paused"
    assert "Paused by asha" in views.synthesize_dev_rationale(events)
    events.append({"seq": 3, "run_id": "br-1", "type": "run_unpaused", "stage": "intake", "actor": "asha",
                   "payload": {"note": "", "status": "active"}})
    assert views.project_ui_manifest(events)["status"] == "active"
