from __future__ import annotations

import pytest

from harness.policy import HarnessError, Member, PermissionDenied
from harness.scope import AcceptanceCriterion, Analysis, Question, Task
from harness.workflow import current, security_passed

CLEAR = {k: True for k in ("who", "what", "where", "data", "rules", "done", "size")}
PASS = {"passed": True, "summary": "All checks passed.", "results": []}
FAIL = {"passed": False, "summary": "Failed: test.", "results": [{"name": "test", "status": "failed"}]}
REVIEW_OK = {"acceptance_criteria_tested": True, "conventions_followed": True, "security_ok": True, "no_secrets": True}
SPEC_KIT = {"initialized": True, "constitution": True, "agents_md": True,
            "commands": ["analyze", "clarify", "implement", "plan", "specify", "tasks"]}
PROFILE = {"stack": ["node"], "commands": {}, "spec_kit": SPEC_KIT}
ANALYSIS_OK = Analysis(critical=0, high=0, constitution_ok=True, summary="Consistent.")
SCANS = [{"type": "open_source", "status": "completed", "error": ""}, {"type": "code", "status": "completed", "error": ""}]
OBSERVED = {"method": "observed", "result": "pass", "url": "http://localhost:8123/", "source": "local",
            "steps": [{"action": "click", "target": "button Show balance", "value": ""}],
            "expected": "Balances per leave type", "observed": "Annual 12, Sick 4"}


def finding(severity="high", id_="CVE-2026-0001", package="lodash", scan="open_source", **extra):
    return {"scan": scan, "severity": severity, "id": id_, "package": package, "version": "4.17.0",
            "fixed_version": "4.17.21", "file": "", "line": None, "fix": "", **extra}


def pass_security(engine, agent, run_id, sha="def5678", baseline=()):
    """Record the baseline (base commit abc1234) and a clean scan of the checked commit."""
    engine.submit_security_scan(agent, run_id, "baseline", "abc1234", SCANS, list(baseline))
    return engine.submit_security_scan(agent, run_id, "change", sha, SCANS, list(baseline))

# Role permissions without approvals, to keep the engine's role checks covered.
STRICT_PERMISSIONS = {
    "viewer": {"view", "comment"},
    "builder": {"view", "comment", "start_run", "request_change", "resume_run"},
}


def strict(name, role):
    return Member(name=name, role=role, permissions=frozenset(STRICT_PERMISSIONS[role]), kind="human")


def start(engine, people):
    run = engine.start_run(people["asha_agent"], "Leave balance widget", "Show leave balance on dashboard",
                           "https://github.com/org/repo")
    return run["id"]


def pass_spec_gate(engine, people, run_id):
    """Approve the optional spec gate when the pipeline has one."""
    run = engine.store.get_run(run_id)
    if run["current_stage"] == "gate_spec":
        engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")


def pass_preview_gate(engine, people, run_id):
    """Approve the UI preview gate when the pipeline has one."""
    run = engine.store.get_run(run_id)
    if engine.pipeline.stage(run["current_stage"]).preview:
        engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")


def route(engine, agent, run_id, *levels, reason="Fits this stage"):
    """Act as the triage agent: one level per pending item, or one level for all of them."""
    triage = engine.store.get_run(run_id)["data"]["triages"][-1]
    items = triage["items"]
    levels = levels if len(levels) == len(items) else levels * len(items)
    return engine.route_feedback(agent, run_id, triage["id"], [
        {"item_id": i["id"], "level": level, "reason": reason} for i, level in zip(items, levels)])


def to_gate_plan(engine, people, run_id, ui=False):
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, PROFILE, "abc1234")
    engine.advance(agent, run_id, "repo_scan")
    assert engine.assess(agent, run_id, CLEAR, [])["decision"] == "proceed"
    engine.advance(agent, run_id, "scope")
    engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", [
        AcceptanceCriterion(id="AC-1", text="Balance is shown per leave type", ui=ui),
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
    engine.decide(people["asha"], approval["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    pass_preview_gate(engine, people, run_id)
    security = engine.agent_view(run_id)["context"]["security"]
    assert security["last_scan"]["passed"] and security["baseline"]["counts"]["critical"] == 0
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    release = engine.store.pending_approval(run_id)
    engine.decide(people["asha"], release["id"], "approve")
    assert engine.store.get_run(run_id)["status"] == "completed"


def test_completed_stages_record_their_duration_with_millisecond_timestamps(engine, people):
    run_id = start(engine, people)
    entered = engine.store.get_run(run_id)["data"]["stage_entered_at"]
    engine.advance(people["asha_agent"], run_id, "intake")
    events = engine.store.run_events(run_id)
    completed = next(e for e in events if e["type"] == "stage_completed")
    assert isinstance(completed["payload"]["duration_ms"], int) and completed["payload"]["duration_ms"] >= 0
    assert len(completed["created_at"]) == len("2026-01-01T00:00:00.000+00:00")
    assert engine.store.get_run(run_id)["data"]["stage_entered_at"] >= entered

    run = engine.store.get_run(run_id)
    run["data"].pop("stage_entered_at")  # a run created before durations were tracked
    with engine.store.tx() as conn:
        engine.store.update_run(conn, run)
    engine.save_repo_profile(people["asha_agent"], run_id, {"stack": ["node"], "commands": {}}, "abc1234")
    engine.advance(people["asha_agent"], run_id, "repo_scan")
    last = [e for e in engine.store.run_events(run_id) if e["type"] == "stage_completed"][-1]
    assert "duration_ms" not in last["payload"]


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


def test_only_the_owner_with_the_right_role_can_decide_and_blocks_are_logged(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    approval = engine.store.pending_approval(run_id)

    with pytest.raises(PermissionDenied):
        engine.decide(strict("asha", "builder"), approval["id"], "approve")  # owner without approve permission
    with pytest.raises(PermissionDenied, match="Only the builder who started"):
        engine.decide(people["priya"], approval["id"], "approve")  # teammate
    with pytest.raises(PermissionDenied):
        engine.decide(people["vik"], approval["id"], "approve")
    with pytest.raises(PermissionDenied):
        engine.decide(people["asha_agent"], approval["id"], "approve")  # agents never approve

    blocked = [e for e in engine.store.events_after(0, run_id) if e["type"] == "action_blocked"]
    assert len(blocked) >= 3
    assert engine.store.pending_approval(run_id)["status"] == "pending"


def start_as(engine, member):
    return engine.start_run(member, "Leave balance widget", "Show leave balance on dashboard",
                            "https://github.com/org/repo")["id"]


def to_gate_spec_as(engine, member):
    run_id = start_as(engine, member)
    engine.advance(member, run_id, "intake")
    engine.save_repo_profile(member, run_id, PROFILE, "abc1234")
    engine.advance(member, run_id, "repo_scan")
    engine.assess(member, run_id, CLEAR, [])
    engine.advance(member, run_id, "scope")
    engine.submit_spec(member, run_id, f"specs/{run_id}/spec.md",
                       [AcceptanceCriterion(id="AC-1", text="Balance is shown per leave type")])
    engine.advance(member, run_id, "spec")
    return run_id


def test_owner_approves_own_gate_and_it_is_recorded(engine, people):
    run_id = to_gate_spec_as(engine, people["raj"])

    engine.decide(people["raj"], engine.store.pending_approval(run_id)["id"], "approve")
    approved = engine.store.find_events("approval_approved", run_id)
    assert approved and approved[-1]["actor"].endswith("raj")


def test_release_gate_needs_release_permission(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    pass_preview_gate(engine, people, run_id)
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    engine.advance(agent, run_id, "pull_request")
    gate_only = Member(name="asha", role="builder", kind="human",
                       permissions=frozenset(STRICT_PERMISSIONS["builder"] | {"approve_gate"}))
    with pytest.raises(PermissionDenied):
        engine.decide(gate_only, engine.store.pending_approval(run_id)["id"], "approve")


def test_reject_sends_back_with_feedback(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    approval = engine.store.pending_approval(run_id)
    with pytest.raises(HarnessError, match="comment"):
        engine.decide(people["asha"], approval["id"], "reject")
    engine.decide(people["asha"], approval["id"], "reject", "Only annual leave for now")
    run = engine.store.get_run(run_id)
    assert run["status"] == "triage" and run["current_stage"] == "gate_plan"
    assert engine.agent_view(run_id)["context"]["triage"]["items"][0]["allowed_levels"] == ["scope", "tasks"]
    route(engine, people["asha_agent"], run_id, "tasks")
    run = engine.store.get_run(run_id)
    assert run["current_stage"] == engine.pipeline.stage("gate_plan").on_reject and run["status"] == "active"
    assert current(run["data"], "plan") is None
    rejected = run["data"]["plan"][-1]
    assert rejected["status"] == "superseded" and rejected["superseded_by"].startswith("feedback_routed#")
    assert "Only annual leave" in engine.guidance(run)

    engine.submit_plan(people["asha_agent"], run_id, f"specs/{run_id}/plan.md", [
        Task(id="T1", title="Annual leave balance only", ac_ids=["AC-1", "AC-2"])],
        f"specs/{run_id}/tasks.md", ANALYSIS_OK)
    plan = current(engine.store.get_run(run_id)["data"], "plan")
    assert plan["id"] == "plan-v2" and plan["triggered_by"] == rejected["superseded_by"]


def test_owner_terminates_a_run_and_it_is_final(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    approval = engine.store.pending_approval(run_id)

    assert engine.cancel(people["asha"], run_id, "  Not needed any more  ")["status"] == "cancelled"
    assert engine.store.get_approval(approval["id"])["status"] == "cancelled"
    assert engine.store.pending_approval(run_id) is None
    event = engine.store.find_events("run_cancelled", run_id)[0]
    assert event["actor"] == "asha" and event["payload"]["reason"] == "Not needed any more"
    assert "terminated" in engine.agent_view(run_id, "status")["next_step"]

    with pytest.raises(HarnessError, match="already cancelled"):
        engine.decide(people["asha"], approval["id"], "approve")
    with pytest.raises(HarnessError, match="terminated"):
        engine.advance(people["asha_agent"], run_id, "gate_plan")
    with pytest.raises(HarnessError, match="finished"):
        engine.request_change(people["asha"], run_id, "Add a month filter")
    with pytest.raises(HarnessError, match="Only escalated"):
        engine.resume(people["asha"], run_id)
    with pytest.raises(HarnessError, match="already cancelled"):
        engine.cancel(people["asha"], run_id)
    engine.escalate(people["asha"], run_id, "late failure")
    assert engine.store.get_run(run_id)["status"] == "cancelled"


def test_only_the_human_owner_can_terminate(engine, people):
    run_id = start(engine, people)
    for member in (people["priya"], people["asha_agent"], people["vik"]):
        with pytest.raises(PermissionDenied):
            engine.cancel(member, run_id)
    assert engine.store.get_run(run_id)["status"] == "active"
    assert any(e["payload"]["action"] == "terminate the build" for e in engine.store.find_events("action_blocked"))


def test_escalated_run_can_be_terminated_but_completed_cannot(engine, people):
    stuck = start(engine, people)
    engine.escalate(people["asha"], stuck, "Needs help")
    assert engine.cancel(people["asha"], stuck)["status"] == "cancelled"
    assert engine.store.find_events("run_cancelled", stuck)[0]["payload"]["reason"] == ""

    done = start(engine, people)
    with engine.store.tx() as conn:
        run = engine.store.get_run(done, conn)
        run["status"] = "completed"
        engine.store.update_run(conn, run)
    with pytest.raises(HarnessError, match="already completed"):
        engine.cancel(people["asha"], done)


def test_failed_checks_escalate_after_retry_limit_and_resume(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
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
    assert run["status"] == "active" and run["data"]["checks_failed_attempts"] == 0


def test_change_request_goes_back_to_spec_and_keeps_pr(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, REVIEW_OK, [])
    engine.advance(agent, run_id, "review")
    pass_preview_gate(engine, people, run_id)
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)

    engine.request_change(people["priya"], run_id, "Also show pending requests")
    assert engine.store.get_run(run_id)["status"] == "triage"
    route(engine, agent, run_id, "scope")
    run = engine.store.get_run(run_id)
    assert run["current_stage"] == "spec"
    assert current(run["data"], "checks") is None and current(run["data"], "review") is None
    assert all(e["status"] == "superseded" for kind in ("spec", "plan", "checks", "security", "review")
               for e in run["data"][kind])
    assert run["data"]["pull_request"]["number"] == 7
    assert "Also show pending requests" in engine.guidance(run)


def test_failed_review_sends_back_to_build(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    result = engine.submit_review(agent, run_id, {**REVIEW_OK, "acceptance_criteria_tested": False}, ["AC-2 untested"])
    assert result["current_stage"] == "review" and result["status"] == "triage"
    assert route(engine, agent, run_id, "code")["current_stage"] == "build"


def test_review_ui_evidence(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", {**PASS, "config_changes": ["tsconfig.json"]})
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    assert engine.agent_view(run_id)["context"]["checks"]["config_changes"] == ["tsconfig.json"]

    with pytest.raises(HarnessError, match="unknown acceptance criteria"):
        engine.submit_review(agent, run_id, REVIEW_OK, [], [{"ac_id": "AC-9", "method": "observed", "result": "pass"}])
    with pytest.raises(HarnessError, match="Incomplete: AC-1"):
        engine.submit_review(agent, run_id, REVIEW_OK, [], [{"ac_id": "AC-1", "method": "observed", "result": "pass"}])

    result = engine.submit_review(agent, run_id, REVIEW_OK, [], [
        {**OBSERVED, "ac_id": "AC-1", "note": "Balances shown"},
        {**OBSERVED, "ac_id": "AC-2", "result": "fail", "note": "No warning at zero"},
    ])
    assert result["passed"] is False and result["status"] == "triage"
    route(engine, agent, run_id, "code")
    assert engine.store.get_run(run_id)["current_stage"] == "build"
    review = engine.store.get_run(run_id)["data"]["review"][-1]
    assert review["findings"] == ["AC-2: UI check failed (observed): No warning at zero"]
    assert [e["method"] for e in review["ui_evidence"]] == ["observed", "observed"]


def to_review(engine, people, ui=True):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id, ui=ui)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    return run_id


def test_ui_criteria_need_observed_browser_evidence(engine, people):
    run_id = to_review(engine, people)
    agent = people["asha_agent"]
    with pytest.raises(HarnessError, match="Missing: AC-1"):
        engine.submit_review(agent, run_id, REVIEW_OK, [])
    with pytest.raises(HarnessError, match="blocked_reason"):
        engine.submit_review(agent, run_id, REVIEW_OK, [], [{"ac_id": "AC-1", "method": "code_read", "result": "pass"}])
    # Non-UI criteria may still be judged from code.
    result = engine.submit_review(agent, run_id, REVIEW_OK, [], [
        {**OBSERVED, "ac_id": "AC-1", "console_errors": ["TypeError: x is undefined"]},
        {"ac_id": "AC-2", "method": "code_read", "result": "pass"},
    ])
    assert result["passed"] is True
    review = current(engine.store.get_run(run_id)["data"], "review")
    assert review["findings"] == ["AC-1: browser console errors: TypeError: x is undefined"]
    assert review["ui_evidence"][0]["steps"][0]["action"] == "click"


def test_ui_criterion_that_cannot_be_opened_escalates(engine, people):
    run_id = to_review(engine, people)
    agent = people["asha_agent"]
    blocked = {"ac_id": "AC-1", "method": "code_read", "result": "pass", "blocked_reason": "No build folder"}
    result = engine.submit_review(agent, run_id, REVIEW_OK, [], [blocked])
    run = engine.store.get_run(run_id)
    assert result["escalated"] and run["status"] == "escalated" and run["current_stage"] == "review"
    assert current(run["data"], "review") is None
    assert "AC-1: No build folder" in engine.store.find_events("run_escalated", run_id)[-1]["payload"]["reason"]

    engine.resume(people["asha"], run_id)
    assert engine.submit_review(agent, run_id, REVIEW_OK, [], [{**OBSERVED, "ac_id": "AC-1"}])["passed"]


def test_failed_ui_check_sends_back_even_when_another_is_blocked(engine, people):
    run_id = to_review(engine, people)
    result = engine.submit_review(people["asha_agent"], run_id, REVIEW_OK, [], [
        {"ac_id": "AC-1", "method": "code_read", "result": "pass", "blocked_reason": "No build folder"},
        {**OBSERVED, "ac_id": "AC-2", "result": "fail"},
    ])
    assert result["status"] == "triage" and not result["escalated"]
    assert route(engine, people["asha_agent"], run_id, "code")["current_stage"] == "build"


def test_ui_evidence_rules_can_be_switched_off(engine, people):
    engine.pipeline.ui_checks.require_observed = False
    run_id = to_review(engine, people)
    result = engine.submit_review(people["asha_agent"], run_id, REVIEW_OK, [],
                                  [{"ac_id": "AC-1", "method": "observed", "result": "pass"}])
    assert result["passed"] is True


UI_DIFF = [{"status": "M", "path": "web/src/Balance.tsx"}, {"status": "A", "path": "web/src/balance.test.ts"}]
API_DIFF = [{"status": "M", "path": "api/balance.py"}]


def to_build(engine, people, ui=True):
    engine.pipeline.ui_checks.require_local_check = True
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id, ui=ui)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    return run_id


def test_build_needs_a_local_ui_check(engine, people):
    run_id = to_build(engine, people)
    agent = people["asha_agent"]
    with pytest.raises(HarnessError, match="ui_checked"):
        engine.advance(agent, run_id, "build")
    assert engine.agent_view(run_id)["context"]["ui_check"]["ui_paths"]
    result = engine.record_ui_check(agent, run_id, "def5678", API_DIFF, [])
    assert result["passed"] and result["outcome"] == "no_ui_change" and result["ui_files"] == []
    engine.advance(agent, run_id, "build")


def test_ui_change_needs_a_passing_local_browser_check(engine, people):
    run_id = to_build(engine, people)
    agent = people["asha_agent"]
    with pytest.raises(HarnessError, match="Missing: AC-1"):
        engine.record_ui_check(agent, run_id, "def5678", UI_DIFF, [])
    with pytest.raises(HarnessError, match="localhost"):
        engine.record_ui_check(agent, run_id, "def5678", UI_DIFF,
                               [{**OBSERVED, "ac_id": "AC-1", "url": "https://example.com/balance"}])
    failed = engine.record_ui_check(agent, run_id, "def5678", UI_DIFF, [{**OBSERVED, "ac_id": "AC-1", "result": "fail"}])
    assert failed["outcome"] == "failed" and not failed["passed"] and failed["ui_files"] == ["web/src/Balance.tsx"]
    assert failed["current_stage"] == "build" and "Fix the failing UI criteria" in failed["next_step"]
    with pytest.raises(HarnessError, match="ui_checked"):
        engine.advance(agent, run_id, "build")

    assert engine.record_ui_check(agent, run_id, "def5679", UI_DIFF, [{**OBSERVED, "ac_id": "AC-1"}])["passed"]
    engine.advance(agent, run_id, "build")
    checks = engine.store.get_run(run_id)["data"]["ui_check"]
    assert [c["outcome"] for c in checks] == ["failed", "passed"] and checks[0]["status"] == "superseded"
    event = engine.store.find_events("ui_check_recorded", run_id)[-1]
    assert event["payload"]["sha"] == "def5679" and event["payload"]["results"][0]["url"] == OBSERVED["url"]


def test_ui_change_without_ui_criteria_goes_back_to_spec(engine, people):
    run_id = to_build(engine, people, ui=False)
    result = engine.record_ui_check(people["asha_agent"], run_id, "def5678", UI_DIFF, [])
    assert result["outcome"] == "needs_ui_criteria" and not result["passed"]
    assert result["current_stage"] == "spec" and result["status"] == "active"
    run = engine.store.get_run(run_id)
    assert "no acceptance criterion has ui: true" in run["data"]["change_requests"][-1]["text"]
    assert current(run["data"], "ui_check") is None


def test_local_ui_check_that_cannot_open_the_app_escalates(engine, people):
    run_id = to_build(engine, people)
    blocked = {"ac_id": "AC-1", "method": "code_read", "result": "pass", "blocked_reason": "App needs a VPN"}
    result = engine.record_ui_check(people["asha_agent"], run_id, "def5678", UI_DIFF, [blocked])
    assert result["outcome"] == "blocked" and result["escalated"] and result["status"] == "escalated"
    assert "AC-1: App needs a VPN" in engine.store.find_events("run_escalated", run_id)[-1]["payload"]["reason"]


def test_going_back_to_build_needs_a_new_ui_check(engine, people):
    run_id = to_build(engine, people)
    agent = people["asha_agent"]
    engine.record_ui_check(agent, run_id, "def5678", API_DIFF, [])
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, {**REVIEW_OK, "security_ok": False}, ["Unescaped name"],
                         [{**OBSERVED, "ac_id": "AC-1"}])
    assert route(engine, agent, run_id, "code")["current_stage"] == "build"
    assert "ui_checked" in engine.agent_view(run_id)["missing_requirements"]


def test_review_fails_when_ui_files_changed_without_ui_criteria(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id, ui=False)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", {**PASS, "changed_files": UI_DIFF})
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    assert engine.agent_view(run_id)["context"]["ui_changes"] == ["web/src/Balance.tsx"]

    result = engine.submit_review(agent, run_id, REVIEW_OK, [])
    assert not result["passed"] and result["current_stage"] == "spec" and result["status"] == "active"
    review = engine.store.get_run(run_id)["data"]["review"][-1]
    assert review["ui_files"] == ["web/src/Balance.tsx"] and "ui: true" in review["findings"][-1]


def test_check_events_are_recorded(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.record_check_event(agent, run_id, "check_step", {"name": "lint", "status": "passed"})
    event = engine.store.find_events("check_step", run_id)[-1]
    assert event["payload"] == {"name": "lint", "status": "passed"} and event["actor"] == agent.actor

    engine.pause(people["asha"], run_id)
    engine.record_check_event(agent, run_id, "check_step", {"name": "test", "status": "passed"})
    assert len(engine.store.find_events("check_step", run_id)) == 1


def to_quality(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.advance(people["asha_agent"], run_id, "build")
    return run_id


def test_security_scan_gates_quality_on_new_critical_and_high(engine, people):
    run_id = to_quality(engine, people)
    agent = people["asha_agent"]
    old = finding("critical", "CVE-2020-1111", "minimist")
    with pytest.raises(HarnessError, match="base commit"):
        engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, [])
    with pytest.raises(HarnessError, match="must scan the base commit"):
        engine.submit_security_scan(agent, run_id, "baseline", "def5678", SCANS, [])
    engine.submit_security_scan(agent, run_id, "baseline", "abc1234", SCANS, [old])
    with pytest.raises(HarnessError, match="until they pass"):
        engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, [])

    engine.record_checks(agent, run_id, "def5678aaaa", PASS)
    with pytest.raises(HarnessError, match="checks passed on"):
        engine.submit_security_scan(agent, run_id, "change", "0123456", SCANS, [])
    with pytest.raises(HarnessError, match="Missing: code"):
        engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS[:1], [])

    # Pre-existing critical and a new medium pass; a new high fails and the run stays in quality.
    medium = finding("medium", "CVE-2026-0002", "qs")
    result = engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, [old, medium])
    assert result["passed"] and result["new_counts"] == {"critical": 0, "high": 0, "medium": 1}
    assert security_passed(engine.store.get_run(run_id)["data"])
    sast = finding("high", "js/sql-injection", "", scan="code", file="src/db.js", line=12)
    result = engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, [old, sast])
    assert not result["passed"] and [f["id"] for f in result["blocking"]] == ["js/sql-injection"]
    assert result["rounds_left"] == engine.pipeline.security.max_rounds - 1
    run = engine.store.get_run(run_id)
    assert run["current_stage"] == "quality"
    with pytest.raises(HarnessError, match="security_passed"):
        engine.advance(agent, run_id, "quality")

    # A fix commit needs passing checks and a new scan; the old passing scan never counts for it.
    engine.record_checks(agent, run_id, "fedcba9", PASS)
    assert not security_passed(engine.store.get_run(run_id)["data"])
    result = engine.submit_security_scan(agent, run_id, "change", "fedcba9", SCANS, [old])
    assert result["passed"]
    engine.advance(agent, run_id, "quality")
    assert engine.store.get_run(run_id)["current_stage"] == "review"


def test_security_rounds_escalate_and_scanner_errors_escalate(engine, people):
    run_id = to_quality(engine, people)
    agent = people["asha_agent"]
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.submit_security_scan(agent, run_id, "baseline", "abc1234", SCANS, [])
    new_high = [finding()]
    for _ in range(engine.pipeline.security.max_rounds):
        assert not engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, new_high)["escalated"]
    result = engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, new_high)
    assert result["escalated"] and engine.store.get_run(run_id)["status"] == "escalated"

    engine.resume(people["asha"], run_id)
    assert engine.store.get_run(run_id)["data"]["security_failed_rounds"] == 0
    broken = [SCANS[0], {"type": "code", "status": "failed", "error": "Opengrep download needs approval"}]
    result = engine.submit_security_scan(agent, run_id, "change", "def5678", broken, [])
    assert result["escalated"]
    reason = engine.store.find_events("run_escalated", run_id)[-1]["payload"]["reason"]
    assert "Opengrep download needs approval" in reason


def test_failed_review_resets_security_rounds(engine, people):
    run_id = to_quality(engine, people)
    agent = people["asha_agent"]
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.submit_security_scan(agent, run_id, "baseline", "abc1234", SCANS, [])
    engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, [finding()])
    engine.submit_security_scan(agent, run_id, "change", "def5678", SCANS, [])
    engine.advance(agent, run_id, "quality")
    engine.submit_review(agent, run_id, {**REVIEW_OK, "security_ok": False}, ["src/a.js: XSS"])
    route(engine, agent, run_id, "code")
    data = engine.store.get_run(run_id)["data"]
    assert data["security_failed_rounds"] == 0 and current(data, "security") is None
    assert data["security_baseline"]["sha"] == "abc1234"


def test_security_rounds_are_timed(engine, people):
    run_id = to_quality(engine, people)
    agent = people["asha_agent"]
    timed = [{**SCANS[0], "duration_s": 12.5}, {**SCANS[1], "duration_s": 30.0}]
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.submit_security_scan(agent, run_id, "baseline", "abc1234", timed, [])
    assert engine.store.get_run(run_id)["data"]["security_baseline"]["scan_durations"] == {"open_source": 12.5, "code": 30.0}
    first = engine.submit_security_scan(agent, run_id, "change", "def5678", timed, [finding()])
    assert first["timing"]["round"] == "first" and first["timing"]["scan_s"] >= 0

    # Fix round: fix pushed, one failed and one passing check attempt, then the rescan.
    engine.record_check_event(agent, run_id, "checks_started", {"attempt": 2})
    engine.record_checks(agent, run_id, "fedcba9", FAIL)
    engine.record_check_event(agent, run_id, "checks_started", {"attempt": 3})
    engine.record_checks(agent, run_id, "fedcba9", PASS)
    result = engine.submit_security_scan(agent, run_id, "change", "fedcba9", timed, [])
    timing = result["timing"]
    assert timing["round"] == "fix" and timing["check_attempts"] == 2
    assert {"fix_s", "checks_s", "rescan_s", "total_s"} <= set(timing)
    assert timing["total_s"] >= timing["fix_s"] + timing["checks_s"] + timing["rescan_s"] - 0.3
    entry = current(engine.store.get_run(run_id)["data"], "security")
    assert entry["timing"] == timing and entry["scan_durations"] == {"open_source": 12.5, "code": 30.0}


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


def test_agent_view_returns_only_what_the_stage_needs(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")

    stage = engine.agent_view(run_id)
    assert stage["run"]["current_stage"] == "build" and stage["current_agent"] == "builder"
    assert set(stage["context"]) == {"spec", "plan", "ui_check"}  # no conventions/commands recorded in this test
    assert "approvals" not in stage and "limits" not in stage and "data" not in stage["run"]

    status = engine.agent_view(run_id, "status")
    assert "context" not in status and status["next_step"]
    full = engine.agent_view(run_id, "full")
    assert len(str(status)) < len(str(stage)) < len(str(full))
    with pytest.raises(HarnessError, match="detail"):
        engine.agent_view(run_id, "everything")


def test_agent_view_stage_context_reads_the_active_checks_version(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")

    for stage_id in ("review", "pull_request"):
        if stage_id == "pull_request":
            engine.submit_review(agent, run_id, REVIEW_OK, [])
            engine.advance(agent, run_id, "review")
            pass_preview_gate(engine, people, run_id)
        context = engine.agent_view(run_id)["context"]
        assert engine.store.get_run(run_id)["current_stage"] == stage_id
        assert context["checks"] == {"sha": "def5678", "passed": True, "summary": context["checks"]["summary"],
                                     "failed_attempts": 0}


def test_check_results_for_agents_are_compact_and_the_event_stays_log_free(engine, people):
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.advance(people["asha_agent"], run_id, "build")
    noise = "\n".join(f"  ok line {i}" for i in range(2000))
    outcome = {"passed": False, "summary": "Failed: test.", "results": [
        {"name": "build", "status": "passed", "command": "npm run build", "exit_code": 0, "output": noise},
        {"name": "test", "status": "failed", "command": "npm test", "exit_code": 1,
         "output": "AssertionError: expected 0 to equal 5\n" + noise},
    ]}
    result = engine.record_checks(people["asha_agent"], run_id, "def5678", outcome)

    build, test = result["results"]
    assert build == {"name": "build", "status": "passed"}
    assert len(test["output"]) <= engine.pipeline.policies.max_output_chars
    assert "AssertionError: expected 0 to equal 5" in test["output"]
    logged = [e for e in engine.store.events_after(0, run_id) if e["type"] == "checks_completed"][0]
    assert logged["payload"]["results"][1]["status"] == "failed" and "output" not in logged["payload"]["results"][1]


def test_response_size_is_counted_per_stage_with_budget_warning(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    warn_at = round(engine.pipeline.tool_budget("intake") * engine.pipeline.policies.budget_warning_ratio)
    for _ in range(warn_at - 1):
        engine.guard_tool(agent, run_id, "get_run")
        assert engine.record_usage(run_id, 100) is None
    engine.guard_tool(agent, run_id, "get_run")
    assert "Finish this stage" in engine.record_usage(run_id, 100)

    usage = engine.store.get_run(run_id)["data"]["usage"]["intake"]
    assert usage["calls"] == warn_at and usage["response_chars"] == 100 * warn_at
    engine.advance(agent, run_id, "intake")
    assert engine.record_usage(run_id, 100) is None  # budget is per stage
