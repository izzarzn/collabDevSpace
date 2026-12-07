from __future__ import annotations

import pytest

from harness.policy import HarnessError, PermissionDenied
from harness.scope import AcceptanceCriterion, Analysis, Question, Task

CLEAR = {k: True for k in ("who", "what", "where", "data", "rules", "done", "size")}
PASS = {"passed": True, "summary": "All checks passed.", "results": []}
FAIL = {"passed": False, "summary": "Failed: test.", "results": [{"name": "test", "status": "failed"}]}
REVIEW_OK = {"acceptance_criteria_tested": True, "conventions_followed": True, "security_ok": True, "no_secrets": True}
SPEC_KIT = {"initialized": True, "constitution": True, "agents_md": True,
            "commands": ["analyze", "clarify", "implement", "plan", "specify", "tasks"]}
PROFILE = {"stack": ["node"], "commands": {}, "spec_kit": SPEC_KIT}
ANALYSIS_OK = Analysis(critical=0, high=0, constitution_ok=True, summary="Consistent.")


def start(engine, people):
    run = engine.start_run(people["asha_agent"], "Leave balance widget", "Show leave balance on dashboard",
                           "https://github.com/org/repo")
    return run["id"]


def pass_spec_gate(engine, people, run_id):
    """Approve the optional spec gate when the pipeline has one."""
    run = engine.store.get_run(run_id)
    if run["current_stage"] == "gate_spec":
        engine.decide(people["priya"], engine.store.pending_approval(run_id)["id"], "approve")


def to_gate_plan(engine, people, run_id):
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, PROFILE, "abc1234")
    engine.advance(agent, run_id, "repo_scan")
    assert engine.assess(agent, run_id, CLEAR, [])["decision"] == "proceed"
    engine.advance(agent, run_id, "scope")
    engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", [
        AcceptanceCriterion(id="AC-1", text="Balance is shown per leave type"),
        AcceptanceCriterion(id="AC-2", text="Zero balance shows a warning"),
    ])
    engine.advance(agent, run_id, "spec")
    pass_spec_gate(engine, people, run_id)
    engine.submit_plan(agent, run_id, f"specs/{run_id}/plan.md", [
        Task(id="T1", title="Add balance API client", ac_ids=["AC-1"]),
        Task(id="T2", title="Render widget with warning", ac_ids=["AC-1", "AC-2"]),
    ], f"specs/{run_id}/tasks.md", ANALYSIS_OK)
    engine.advance(agent, run_id, "plan")
    return engine.store.get_run(run_id)


def test_happy_path_reaches_done(engine, people):
    run_id = start(engine, people)
    run = to_gate_plan(engine, people, run_id)
    assert run["status"] == "waiting_approval" and run["current_stage"] == "gate_plan"

    approval = engine.store.pending_approval(run_id)
    engine.decide(people["priya"], approval["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    release = engine.store.pending_approval(run_id)
    engine.decide(people["raj"], release["id"], "approve")
    assert engine.store.get_run(run_id)["status"] == "completed"


def test_cannot_skip_requirements(engine, people):
    run_id = start(engine, people)
    engine.advance(people["asha_agent"], run_id, "intake")
    with pytest.raises(HarnessError, match="repo_profile"):
        engine.advance(people["asha_agent"], run_id, "repo_scan")


def test_advance_is_idempotent(engine, people):
    run_id = start(engine, people)
    engine.advance(people["asha_agent"], run_id, "intake")
    again = engine.advance(people["asha_agent"], run_id, "intake")
    assert again["already_advanced"] is True


def test_self_approval_and_wrong_role_are_blocked_and_logged(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    approval = engine.store.pending_approval(run_id)

    with pytest.raises(PermissionDenied):
        engine.decide(people["asha"], approval["id"], "approve")  # owner + builder role
    with pytest.raises(PermissionDenied):
        engine.decide(people["vik"], approval["id"], "approve")  # viewer
    with pytest.raises(PermissionDenied):
        engine.decide(people["asha_agent"], approval["id"], "approve")  # agents never approve

    blocked = [e for e in engine.store.events_after(0, run_id) if e["type"] == "action_blocked"]
    assert len(blocked) >= 2
    assert engine.store.pending_approval(run_id)["status"] == "pending"


def test_release_gate_needs_release_manager(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["priya"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    with pytest.raises(PermissionDenied):
        engine.decide(people["priya"], engine.store.pending_approval(run_id)["id"], "approve")


def test_reject_sends_back_with_feedback(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    approval = engine.store.pending_approval(run_id)
    with pytest.raises(HarnessError, match="comment"):
        engine.decide(people["priya"], approval["id"], "reject")
    engine.decide(people["priya"], approval["id"], "reject", "Only annual leave for now")
    run = engine.store.get_run(run_id)
    assert run["current_stage"] == engine.pipeline.stage("gate_plan").on_reject and run["status"] == "active"
    assert "plan" not in run["data"]
    assert "Only annual leave" in engine.guidance(run)


def test_failed_checks_escalate_after_retry_limit_and_resume(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["priya"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    for attempt in range(engine.pipeline.checks.max_retries):
        result = engine.record_checks(agent, run_id, "def5678", FAIL)
        assert not result["escalated"]
    result = engine.record_checks(agent, run_id, "def5678", FAIL)
    assert result["escalated"]
    assert engine.store.get_run(run_id)["status"] == "escalated"
    with pytest.raises(HarnessError):
        engine.record_checks(agent, run_id, "def5678", PASS)

    with pytest.raises(PermissionDenied):
        engine.resume(people["vik"], run_id)
    engine.resume(people["asha"], run_id)
    run = engine.store.get_run(run_id)
    assert run["status"] == "active" and run["data"]["checks"]["failed_attempts"] == 0


def test_change_request_goes_back_to_spec_and_keeps_pr(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["priya"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)

    engine.request_change(people["priya"], run_id, "Also show pending requests")
    run = engine.store.get_run(run_id)
    assert run["current_stage"] == "spec"
    assert "checks" not in run["data"] and "review" not in run["data"]
    assert run["data"]["pull_request"]["number"] == 7
    assert "Also show pending requests" in engine.guidance(run)


def test_failed_review_sends_back_to_build(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["priya"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.advance(agent, run_id, "quality")
    result = engine.submit_review(agent, run_id, {**REVIEW_OK, "acceptance_criteria_tested": False}, ["AC-2 untested"])
    assert result["current_stage"] == "build"


def test_scope_questions_then_assumptions(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, PROFILE, "abc1234")
    engine.advance(agent, run_id, "repo_scan")
    vague = {**CLEAR, "who": False, "where": False}

    with pytest.raises(HarnessError, match="questions"):
        engine.assess(agent, run_id, vague, [])
    questions = [
        Question(id="q1", text="Who is this for?", checklist_item="who", options=["Employee", "Manager"],
                 recommended="Employee"),
        Question(id="q2", text="Which screen?", checklist_item="where", options=["Dashboard", "Leave page"],
                 recommended="Dashboard"),
    ]
    assert engine.assess(agent, run_id, vague, questions)["decision"] == "ask"
    engine.record_clarifications(agent, run_id, [], [])
    assert engine.assess(agent, run_id, vague, questions)["decision"] == "ask"
    assert engine.assess(agent, run_id, vague, [])["decision"] == "assume"
    with pytest.raises(HarnessError):
        engine.advance(agent, run_id, "scope")  # assumptions not recorded yet
    engine.record_clarifications(agent, run_id, [], ["Audience: Employee", "Screen: Dashboard"])
    engine.advance(agent, run_id, "scope")


def test_spec_and_plan_size_limits(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, PROFILE, "abc1234")
    engine.advance(agent, run_id, "repo_scan")
    engine.assess(agent, run_id, CLEAR, [])
    engine.advance(agent, run_id, "scope")
    too_many = [AcceptanceCriterion(id=f"AC-{i}", text=f"Criterion number {i}") for i in range(1, 8)]
    with pytest.raises(HarnessError, match="slices"):
        engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", too_many)
    with pytest.raises(HarnessError, match="relative path"):
        engine.submit_spec(agent, run_id, "../outside.md", too_many[:2])
    engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", too_many[:2])
    engine.advance(agent, run_id, "spec")
    pass_spec_gate(engine, people, run_id)
    with pytest.raises(HarnessError, match="Not covered"):
        engine.submit_plan(agent, run_id, f"specs/{run_id}/plan.md", [Task(id="T1", title="Only one", ac_ids=["AC-1"])],
                           f"specs/{run_id}/tasks.md", ANALYSIS_OK)


def test_viewer_cannot_start_run(engine, people):
    with pytest.raises(PermissionDenied):
        engine.start_run(people["vik"], "Some feature", "Some idea text", "https://github.com/org/repo")


def test_start_run_retry_with_client_key_returns_same_run(engine, people):
    a = engine.start_run(people["asha_agent"], "Feature", "Idea text here", "https://github.com/o/r", client_key="k1")
    b = engine.start_run(people["asha_agent"], "Feature", "Idea text here", "https://github.com/o/r", client_key="k1")
    assert a["id"] == b["id"]
    assert len(engine.store.list_runs()) == 1
