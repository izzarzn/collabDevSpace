from __future__ import annotations

import pytest
import yaml
from test_workflow import (ANALYSIS_OK, PASS, REVIEW_OK, pass_security, route, start, to_gate_plan, to_gate_spec_as,
                           to_quality)

from harness.config import ROOT_DIR
from harness.pipeline import Pipeline
from harness.policy import HarnessError, PermissionDenied
from harness.scope import Task
from harness.workflow import current

TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"


def to_preview(engine, people, outcome=PASS):
    run_id = to_quality(engine, people)
    agent = people["asha_agent"]
    engine.record_checks(agent, run_id, "def5678", outcome)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    assert engine.store.get_run(run_id)["current_stage"] == "gate_preview"
    return run_id


def reject(engine, people, run_id, comment):
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "reject", comment)


def to_build(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    return run_id


def events(engine, run_id, type_):
    return engine.store.find_events(type_, run_id)


def test_preview_rejection_waits_for_triage_then_goes_back_to_spec(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Follow the full Figma design")

    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("triage", "gate_preview")
    brief = engine.agent_view(run_id)
    assert brief["current_agent"] == "triage"
    assert "route_feedback" in brief["policy"]["allowed_tools"] and "submit_review" not in brief["policy"]["allowed_tools"]
    triage = brief["context"]["triage"]
    assert triage["items"][0]["allowed_levels"] == ["scope", "tasks", "code"]
    assert [c["id"] for c in triage["spec"]["acceptance_criteria"]] == ["AC-1", "AC-2"]
    assert triage["checked_sha"] == "def5678" and "route_feedback" in brief["next_step"]

    with pytest.raises(HarnessError, match="Run is 'triage'"):
        engine.advance(agent, run_id, "gate_preview")

    result = route(engine, agent, run_id, "scope", reason="Needs new acceptance criteria")
    assert result["moved_to"] == "spec" and result["current_stage"] == "spec"
    run = engine.store.get_run(run_id)
    assert run["status"] == "active"
    assert all(e["status"] == "superseded" for kind in ("spec", "plan", "checks", "security", "review")
               for e in run["data"][kind])
    assert run["data"]["change_requests"][-1]["text"] == "Follow the full Figma design"
    assert "Follow the full Figma design" in engine.guidance(run)
    routed = events(engine, run_id, "feedback_routed")[-1]["payload"]
    assert routed["routed_by"] == "agent" and routed["routes"][0]["back_to"] == "spec"


def test_stage_agents_are_blocked_during_triage_without_escalating(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    for _ in range(engine.pipeline.policies.max_consecutive_errors + 1):
        with pytest.raises(PermissionDenied, match="triaged"):
            engine.guard_tool(agent, run_id, "submit_review")
        assert engine.note_tool_error(agent, run_id, "submit_review", "blocked") is False
        with pytest.raises(HarnessError, match="Run is 'triage'"):
            engine.advance(agent, run_id, "gate_preview")
        assert engine.note_tool_error(agent, run_id, "advance_stage", "not active") is False
    assert engine.store.get_run(run_id)["status"] == "triage"


def test_repeated_bad_routes_escalate(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    results = [engine.note_tool_error(agent, run_id, "route_feedback", "exactly once")
               for _ in range(engine.pipeline.policies.max_consecutive_errors)]
    assert results[-1] is True and engine.store.get_run(run_id)["status"] == "escalated"


def test_route_feedback_validates_levels_items_and_is_safe_to_retry(engine, people):
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    reject(engine, people, run_id, "Split T2")
    triage_id = engine.store.get_run(run_id)["data"]["triages"][-1]["id"]

    with pytest.raises(HarnessError, match="Unknown triage"):
        engine.route_feedback(agent, run_id, "tri-99", [])
    with pytest.raises(HarnessError, match="exactly once"):
        engine.route_feedback(agent, run_id, triage_id, [])
    with pytest.raises(HarnessError, match="can only go to: scope, tasks"):
        route(engine, agent, run_id, "code")

    first = route(engine, agent, run_id, "tasks")
    again = route(engine, agent, run_id, "tasks")
    assert again["already_routed"] and again["moved_to"] == first["moved_to"] == "plan"
    assert again["status"] == engine.store.get_run(run_id)["status"] == "active"
    assert len(events(engine, run_id, "feedback_routed")) == 1


def test_spec_gate_rejection_needs_no_triage(engine, people):
    run_id = to_gate_spec_as(engine, people["asha_agent"])
    reject(engine, people, run_id, "AC-1 must name the leave types")
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("active", "spec")
    assert not events(engine, run_id, "triage_started")
    assert events(engine, run_id, "feedback_routed")[-1]["payload"]["routed_by"] == "harness"


def test_change_request_for_a_later_stage_waits_there(engine, people):
    agent = people["asha_agent"]
    run_id = to_gate_spec_as(engine, agent)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.request_change(people["priya"], run_id, "Round the corners of the cards")
    assert engine.store.get_run(run_id)["status"] == "triage"

    result = route(engine, agent, run_id, "code")
    run = engine.store.get_run(run_id)
    assert result["moved_to"] is None and (run["status"], run["current_stage"]) == ("active", "plan")
    assert run["data"]["feedback"][-1]["back_to"] == "build"
    assert "Round the corners" not in engine.guidance(run)

    engine.submit_plan(agent, run_id, f"specs/{run_id}/plan.md",
                       [Task(id="T1", title="Balance widget", ac_ids=["AC-1"])], f"specs/{run_id}/tasks.md", ANALYSIS_OK)
    engine.advance(agent, run_id, "plan")
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    assert "Round the corners" in engine.guidance(engine.store.get_run(run_id))


def test_change_request_at_a_gate_keeps_or_cancels_the_approval(engine, people):
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    approval = engine.store.pending_approval(run_id)

    engine.request_change(people["priya"], run_id, "Use a table instead of cards")
    route(engine, agent, run_id, "code")
    assert engine.store.get_run(run_id)["status"] == "waiting_approval"
    assert engine.store.pending_approval(run_id)["id"] == approval["id"]

    engine.request_change(people["priya"], run_id, "Add a task for the export button")
    route(engine, agent, run_id, "tasks")
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("active", "plan")
    assert engine.store.pending_approval(run_id) is None


def test_owner_approves_during_triage_and_the_feedback_is_kept(engine, people):
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.request_change(people["priya"], run_id, "Use a table instead of cards")
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")

    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("triage", "build")
    assert run["data"]["triages"][-1]["resume_status"] == "active"
    route(engine, agent, run_id, "code")
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("active", "build")
    assert "Use a table instead of cards" in engine.guidance(run)


def test_owner_rejects_during_triage_into_the_same_triage(engine, people):
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.request_change(people["priya"], run_id, "Round the corners of the cards")
    reject(engine, people, run_id, "Split T2 into two tasks")

    run = engine.store.get_run(run_id)
    items = run["data"]["triages"][-1]["items"]
    assert run["status"] == "triage" and [i["source"] for i in items] == ["change_requested", "approval_rejected"]
    assert items[1]["allowed_levels"] == ["scope", "tasks"]
    assert len(events(engine, run_id, "triage_started")) == 1
    assert route(engine, agent, run_id, "code", "tasks")["moved_to"] == "plan"


def test_release_approval_is_refused_while_feedback_waits(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    engine.request_change(people["priya"], run_id, "Rename the widget title")

    release = engine.store.pending_approval(run_id)
    with pytest.raises(HarnessError, match="drop the feedback"):
        engine.decide(people["asha"], release["id"], "approve")
    reject(engine, people, run_id, "Also fix the footer")
    assert route(engine, agent, run_id, "code")["moved_to"] == "build"


def test_change_request_on_an_escalated_run(engine, people):
    agent = people["asha_agent"]
    run_id = to_build(engine, people)
    engine.escalate(agent, run_id, "Stuck on the API")

    engine.request_change(people["asha"], run_id, "Mock the API with synthetic data")
    assert engine.store.get_run(run_id)["status"] == "triage"
    route(engine, agent, run_id, "code")
    assert engine.store.get_run(run_id)["status"] == "escalated"  # nothing moved: the human still has to resume

    engine.request_change(people["asha"], run_id, "Drop the export criterion")
    route(engine, agent, run_id, "scope")
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("escalated", "spec")  # moved, but still escalated
    engine.resume(people["asha"], run_id)
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("active", "spec")


def test_several_items_go_back_to_the_earliest_stage(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Button is misaligned")
    engine.request_change(people["priya"], run_id, "Load balances from the new endpoint")
    assert len(engine.store.get_run(run_id)["data"]["triages"][-1]["items"]) == 2

    with pytest.raises(HarnessError, match="exactly once"):
        engine.route_feedback(agent, run_id, "tri-1", [{"item_id": 1, "level": "code", "reason": "UI fix"}])
    result = route(engine, agent, run_id, "code", "tasks")
    assert result["moved_to"] == "plan"
    feedback = engine.store.get_run(run_id)["data"]["feedback"]
    assert [(f["back_to"], f["comment"]) for f in feedback[-2:]] == [
        ("build", "Button is misaligned"), ("plan", "Load balances from the new endpoint")]


def test_failed_reviews_escalate_after_the_limit_and_resume_into_triage(engine, people):
    agent = people["asha_agent"]
    run_id = to_quality(engine, people)
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    run = engine.store.get_run(run_id)
    run["data"]["review_send_backs"] = engine.pipeline.remediation.max_review_send_backs
    with engine.store.tx() as conn:
        engine.store.update_run(conn, run)

    result = engine.submit_review(agent, run_id, {**REVIEW_OK, "acceptance_criteria_tested": False}, ["AC-2 untested"])
    assert result["status"] == "escalated"
    assert "AI review failed" in events(engine, run_id, "run_escalated")[-1]["payload"]["reason"]
    engine.resume(people["asha"], run_id)
    run = engine.store.get_run(run_id)
    assert run["status"] == "triage" and run["data"]["review_send_backs"] == 0
    assert route(engine, agent, run_id, "code")["current_stage"] == "build"


def test_triage_budget_escalates_and_resume_gives_a_fresh_one(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    for _ in range(engine.pipeline.remediation.triage_tool_budget):
        engine.guard_tool(agent, run_id, "get_run")
    with pytest.raises(HarnessError, match="budget used up in triage"):
        engine.guard_tool(agent, run_id, "get_run")
    assert engine.store.get_run(run_id)["status"] == "escalated"
    assert events(engine, run_id, "budget_exceeded")[-1]["payload"]["triage"] is True

    engine.resume(people["asha"], run_id)
    run = engine.store.get_run(run_id)
    assert run["status"] == "triage" and run["data"]["usage"]["triage"]["calls"] == 0


def test_feedback_text_and_reasons_are_masked(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, f"Use token {TOKEN} for the API")
    assert TOKEN not in str(engine.agent_view(run_id)["context"])
    route(engine, agent, run_id, "code", reason=f"Mentions {TOKEN}")
    run = engine.store.get_run(run_id)
    assert TOKEN not in str(run["data"]["feedback"]) and TOKEN not in str(run["data"]["triages"])


def test_triage_context_carries_the_checked_patch_masked_and_capped(engine, people):
    patch = f"diff --git a/app.js b/app.js\n+const key = '{TOKEN}';\n" + "+x\n" * 20_000
    engine.read_artifact = lambda run_id, name: patch if name == "attempt-1.patch" else None
    run_id = to_preview(engine, people, {**PASS, "artifact_refs": ["attempt-1.patch", "attempt-1-test.log"]})
    reject(engine, people, run_id, "Fix the spacing")
    triage = engine.agent_view(run_id)["context"]["triage"]
    assert triage["diff"].startswith("diff --git a/app.js") and TOKEN not in triage["diff"]
    assert triage["diff_truncated"] is True and len(triage["diff"]) == 30_000


def test_feedback_waiting_for_triage_is_capped(engine, people):
    run_id = to_build(engine, people)
    for n in range(20):
        engine.request_change(people["priya"], run_id, f"Change number {n}")
    with pytest.raises(HarnessError, match="already waiting"):
        engine.request_change(people["priya"], run_id, "One change too many")
    assert len(engine.store.get_run(run_id)["data"]["triages"][-1]["items"]) == 20


def test_triage_switched_off_uses_default_routes(engine, people):
    engine.pipeline.remediation.triage = False
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    assert engine.store.get_run(run_id)["current_stage"] == "build"

    other = start(engine, people)
    to_gate_plan(engine, people, other)
    reject(engine, people, other, "Split T2")
    assert engine.store.get_run(other)["current_stage"] == "plan"

    engine.request_change(people["priya"], run_id, "Add a pending requests list")
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("active", "spec")
    assert not events(engine, run_id, "triage_started") and current(run["data"], "plan") is None


def test_pause_and_terminate_during_triage(engine, people):
    agent, owner = people["asha_agent"], people["asha"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    assert engine.pause(owner, run_id)["status"] == "paused"
    with pytest.raises(HarnessError, match="Run is 'paused'"):
        route(engine, agent, run_id, "code")
    assert engine.unpause(owner, run_id)["status"] == "triage"

    engine.pause(owner, run_id)
    engine.cancel(owner, run_id, "Not needed")
    run = engine.store.get_run(run_id)
    assert run["status"] == "cancelled" and "paused_from" not in run["data"]
    assert run["data"]["triages"][-1]["status"] == "cancelled"
    with pytest.raises(HarnessError, match="terminated"):
        engine.note(agent, run_id, "Still working")


def test_approving_while_escalated_keeps_the_escalation_and_the_feedback(engine, people):
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.request_change(people["priya"], run_id, "Use a table instead of cards")
    assert engine.escalate(agent, run_id, "Unsure what the change means") is True
    assert engine.escalate(agent, run_id, "Again") is False

    assert engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")["status"] == "escalated"
    run = engine.store.get_run(run_id)
    assert (run["status"], run["current_stage"]) == ("escalated", "build")
    assert run["data"]["triages"][-1]["status"] == "pending"

    engine.resume(people["asha"], run_id)
    run = engine.store.get_run(run_id)
    assert run["status"] == "triage" and run["data"]["triages"][-1]["resume_status"] == "active"
    route(engine, agent, run_id, "code")
    assert engine.store.get_run(run_id)["status"] == "active"


def test_rejecting_while_escalated_with_open_triage_queues_the_feedback(engine, people):
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.request_change(people["priya"], run_id, "Use a table instead of cards")
    engine.escalate(agent, run_id, "Stuck")
    reject(engine, people, run_id, "Split T2")
    run = engine.store.get_run(run_id)
    assert run["status"] == "escalated" and len(run["data"]["triages"][-1]["items"]) == 2
    assert len(events(engine, run_id, "triage_started")) == 1


def test_release_cannot_be_approved_while_escalated(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    engine.escalate(agent, run_id, "PR checks are red")
    with pytest.raises(HarnessError, match="Resume it before approving the release"):
        engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.resume(people["asha"], run_id)
    assert engine.store.get_run(run_id)["status"] == "waiting_approval"


def test_feedback_on_a_run_escalated_during_triage_keeps_it_escalated(engine, people):
    agent = people["asha_agent"]
    run_id = to_preview(engine, people)
    reject(engine, people, run_id, "Fix the spacing")
    for _ in range(engine.pipeline.remediation.triage_tool_budget):
        engine.guard_tool(agent, run_id, "get_run")
    with pytest.raises(HarnessError, match="budget used up"):
        engine.guard_tool(agent, run_id, "get_run")

    engine.request_change(people["priya"], run_id, "Load balances from the new endpoint")
    run = engine.store.get_run(run_id)
    assert run["status"] == "escalated" and len(run["data"]["triages"][-1]["items"]) == 2
    assert run["data"]["usage"]["triage"]["calls"] == engine.pipeline.remediation.triage_tool_budget
    engine.resume(people["asha"], run_id)
    assert route(engine, agent, run_id, "code", "tasks")["status"] == "active"


def test_triage_follows_spec_kit_analyze(engine, people):
    run_id = to_preview(engine, people)  # PROFILE has Spec Kit
    reject(engine, people, run_id, "Fix the spacing")
    brief = engine.agent_view(run_id)
    assert brief["current_agent"] == "triage" and brief["policy"]["speckit"] == ["analyze"]
    assert "/speckit.analyze" in brief["next_step"] and "route_feedback" in brief["next_step"]
    triage = brief["context"]["triage"]
    assert triage["constitution"] == ".specify/memory/constitution.md"
    assert triage["feature_dir"] == f"specs/{run_id}"


def test_triage_without_spec_kit_gets_no_commands(engine, people):
    engine.pipeline.sdd.require_spec_kit = False
    run_id = to_preview(engine, people)
    with engine.store.tx() as conn:
        run = engine.store.get_run(run_id, conn)
        run["data"]["repo_profile"]["spec_kit"] = {"initialized": False}
        engine.store.update_run(conn, run)
    reject(engine, people, run_id, "Fix the spacing")
    brief = engine.agent_view(run_id)
    assert brief["policy"]["speckit"] == [] and "/speckit." not in brief["next_step"]
    assert "constitution" not in brief["context"]["triage"]


def test_resume_returns_to_the_pending_approval(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.escalate(people["asha_agent"], run_id, "Needs a decision")
    assert engine.resume(people["asha"], run_id)["status"] == "waiting_approval"
    assert events(engine, run_id, "run_resumed")[-1]["payload"]["status"] == "waiting_approval"


def load_raw_pipeline() -> dict:
    with open(ROOT_DIR / "pipeline.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.mark.parametrize("change, error", [
    (lambda p: p["remediation"].update(scope="build", code="spec"), "pipeline order"),
    (lambda p: p["remediation"].update(tasks="gate_plan"), "non-gate"),
    (lambda p: next(s for s in p["stages"] if s["id"] == "gate_plan").update(on_reject="scope"), "on_reject"),
    (lambda p: next(s for s in p["stages"] if s["id"] == "review")["tools"].append("route_feedback"), "only for triage"),
    (lambda p: p.update(change_request_stage="spec"), "replaced by remediation.scope"),
    (lambda p: p["remediation"].update(auto_triage=True), "triage agent routes feedback"),
    (lambda p: p["remediation"].update(speckit=["implement"]), "triage is read-only"),
])
def test_pipeline_validates_remediation(change, error):
    raw = load_raw_pipeline()
    change(raw)
    with pytest.raises(ValueError, match=error):
        Pipeline.model_validate(raw)
