"""Harness policies: stage tool allow-lists, tool budgets, error limits, Spec-Driven Development and agent files."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.agent_policy import check_agents, read_frontmatter_tools
from harness.config import ROOT_DIR
from harness.pipeline import HARNESS_TOOLS
from harness.policy import HarnessError, PermissionDenied
from harness.repo import detect_spec_kit
from harness.scope import AcceptanceCriterion, Analysis, Task
from harness.workflow import current
from test_workflow import ANALYSIS_OK, CLEAR, PROFILE, start


def to_spec_stage(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, PROFILE, "abc1234")
    engine.advance(agent, run_id, "repo_scan")
    engine.assess(agent, run_id, CLEAR, [])
    engine.advance(agent, run_id, "scope")
    return run_id


def events(engine, run_id, type_):
    return [e for e in engine.store.events_after(0, run_id) if e["type"] == type_]


# ----------------------------------------------------------------- tool allow-list
def test_tool_not_allowed_in_stage_is_blocked_and_logged(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.guard_tool(agent, run_id, "get_run")  # always allowed
    with pytest.raises(PermissionDenied, match="not allowed in stage 'intake'"):
        engine.guard_tool(agent, run_id, "submit_plan")
    blocked = events(engine, run_id, "action_blocked")
    assert blocked and blocked[-1]["payload"]["action"] == "call submit_plan"


def test_get_run_exposes_stage_policy(engine, people):
    run_id = to_spec_stage(engine, people)
    policy = engine.view(run_id)["policy"]
    assert "submit_spec" in policy["allowed_tools"] and "submit_plan" not in policy["allowed_tools"]
    assert policy["speckit"] == ["specify", "clarify"]
    assert policy["feature_dir"] == f"specs/{run_id}"
    assert "/speckit.specify" in engine.view(run_id)["next_step"]


def test_only_the_build_stage_may_submit_a_ui_check(engine):
    allowed = [s.id for s in engine.pipeline.stages if "submit_ui_check" in engine.pipeline.allowed_tools(s.id)]
    assert allowed == ["build"] and "ui_checked" in engine.pipeline.stage("build").requires


# ------------------------------------------------------------------ budgets
def test_tool_budget_escalates_and_resume_resets(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    budget = engine.pipeline.tool_budget("intake")
    for _ in range(budget):
        engine.guard_tool(agent, run_id, "get_run")
    with pytest.raises(HarnessError, match="budget"):
        engine.guard_tool(agent, run_id, "get_run")
    assert engine.store.get_run(run_id)["status"] == "escalated"
    assert events(engine, run_id, "budget_exceeded")
    engine.guard_tool(agent, run_id, "escalate")  # unmetered: stopping always works

    engine.resume(people["asha"], run_id)
    engine.guard_tool(agent, run_id, "get_run")
    assert engine.store.get_run(run_id)["data"]["usage"]["intake"]["calls"] == 1


def test_other_members_do_not_use_the_owners_budget(engine, people):
    run_id = start(engine, people)
    for _ in range(engine.pipeline.tool_budget("intake") + 2):
        engine.guard_tool(people["priya"], run_id, "get_run")
    assert engine.store.get_run(run_id)["status"] == "active"


def test_new_stage_visit_gets_fresh_budget_but_keeps_total(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.guard_tool(agent, run_id, "get_run")
    engine.advance(agent, run_id, "intake")
    engine.guard_tool(agent, run_id, "scan_repo")
    usage = engine.store.get_run(run_id)["data"]["usage"]
    assert usage["intake"]["total_calls"] == 1 and usage["repo_scan"]["calls"] == 1


# --------------------------------------------------------- consecutive errors
def test_repeated_rejected_calls_escalate(engine, people):
    run_id = start(engine, people)
    agent = people["asha_agent"]
    limit = engine.pipeline.policies.max_consecutive_errors
    for i in range(limit - 1):
        assert engine.note_tool_error(agent, run_id, "advance_stage", "Missing: repo_profile") is False
    engine.note_tool_success(run_id)  # progress resets the counter
    for i in range(limit - 1):
        assert engine.note_tool_error(agent, run_id, "advance_stage", "Missing: repo_profile") is False
    assert engine.note_tool_error(agent, run_id, "advance_stage", "Missing: repo_profile") is True
    assert engine.store.get_run(run_id)["status"] == "escalated"


# ------------------------------------------------------------------- Spec Kit
def test_repo_without_spec_kit_cannot_leave_repo_scan(engine, people):
    engine.pipeline.sdd.require_spec_kit = True
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, {"stack": ["node"], "commands": {}}, "abc1234")
    with pytest.raises(HarnessError, match="specify init"):
        engine.advance(agent, run_id, "repo_scan")


def test_spec_kit_switch_off_lets_repos_without_it_through(engine, people):
    engine.pipeline.sdd.require_spec_kit = False
    run_id = start(engine, people)
    agent = people["asha_agent"]
    engine.advance(agent, run_id, "intake")
    engine.save_repo_profile(agent, run_id, {"stack": ["node"], "commands": {}}, "abc1234")
    engine.advance(agent, run_id, "repo_scan")
    engine.assess(agent, run_id, CLEAR, [])
    engine.advance(agent, run_id, "scope")
    view = engine.view(run_id)
    assert view["policy"]["speckit"] == [] and "/speckit." not in view["next_step"]
    assert view["policy"]["feature_dir"] == f"specs/{run_id}"  # same files, written by the agents


def test_spec_kit_switch_off_still_uses_spec_kit_when_repo_has_it(engine, people):
    engine.pipeline.sdd.require_spec_kit = False
    run_id = to_spec_stage(engine, people)  # PROFILE has Spec Kit
    assert engine.view(run_id)["policy"]["speckit"] == ["specify", "clarify"]


def test_spec_must_live_in_feature_dir_without_open_clarifications(engine, people):
    run_id = to_spec_stage(engine, people)
    agent = people["asha_agent"]
    ac = [AcceptanceCriterion(id="AC-1", text="Balance is shown per leave type")]
    with pytest.raises(HarnessError, match="feature folder"):
        engine.submit_spec(agent, run_id, "docs/spec.md", ac)
    with pytest.raises(HarnessError, match="NEEDS CLARIFICATION"):
        engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", ac, open_clarifications=1)
    engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", ac)
    assert current(engine.store.get_run(run_id)["data"], "spec")["open_clarifications"] == 0


def test_plan_needs_tasks_file_and_clean_analysis(engine, people):
    run_id = to_spec_stage(engine, people)
    agent = people["asha_agent"]
    engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md",
                       [AcceptanceCriterion(id="AC-1", text="Balance is shown per leave type")])
    engine.advance(agent, run_id, "spec")
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    folder, tasks = f"specs/{run_id}", [Task(id="T001", title="Balance API client", ac_ids=["AC-1"])]
    with pytest.raises(HarnessError, match="speckit.tasks"):
        engine.submit_plan(agent, run_id, f"{folder}/plan.md", tasks)
    with pytest.raises(HarnessError, match="speckit.analyze"):
        engine.submit_plan(agent, run_id, f"{folder}/plan.md", tasks, f"{folder}/tasks.md")
    with pytest.raises(HarnessError, match="constitution"):
        engine.submit_plan(agent, run_id, f"{folder}/plan.md", tasks, f"{folder}/tasks.md",
                           Analysis(critical=1, constitution_ok=False))
    engine.submit_plan(agent, run_id, f"{folder}/plan.md", tasks, f"{folder}/tasks.md", ANALYSIS_OK)
    plan = current(engine.store.get_run(run_id)["data"], "plan")
    assert plan["tasks_path"] == f"{folder}/tasks.md" and plan["analysis"]["critical"] == 0


def test_detect_spec_kit(tmp_path: Path):
    assert detect_spec_kit(tmp_path)["initialized"] is False
    (tmp_path / ".specify" / "memory").mkdir(parents=True)
    constitution = tmp_path / ".specify" / "memory" / "constitution.md"
    constitution.write_text("# [PROJECT_NAME] Constitution\n", encoding="utf-8")
    (tmp_path / ".github" / "agents").mkdir(parents=True)
    (tmp_path / ".github" / "agents" / "speckit.specify.agent.md").write_text("x", encoding="utf-8")
    kit = detect_spec_kit(tmp_path)
    assert kit["initialized"] and not kit["constitution"] and kit["commands"] == ["specify"]
    constitution.write_text("# Leave App Constitution\n- Tests first\n", encoding="utf-8")
    assert detect_spec_kit(tmp_path)["constitution"] is True


def test_detect_spec_kit_commands_installed_as_skills(tmp_path: Path):
    (tmp_path / ".specify").mkdir()
    for cmd in ("specify", "plan"):
        (tmp_path / ".github" / "skills" / f"speckit-{cmd}").mkdir(parents=True)
        (tmp_path / ".github" / "skills" / f"speckit-{cmd}" / "SKILL.md").write_text("x", encoding="utf-8")
    (tmp_path / ".github" / "skills" / "speckit-tasks").mkdir()  # no SKILL.md: not a command
    (tmp_path / ".github" / "agents").mkdir()
    (tmp_path / ".github" / "agents" / "speckit.clarify.agent.md").write_text("x", encoding="utf-8")
    assert detect_spec_kit(tmp_path)["commands"] == ["clarify", "plan", "specify"]


# --------------------------------------------------------------- agent files
def test_pipeline_tool_names_match_mcp_server():
    import asyncio

    from harness.mcp_server import create_mcp

    class _E:  # create_mcp only registers tools; it does not call the engine
        pipeline = None

    mcp = create_mcp(_E(), None)  # type: ignore[arg-type]
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == set(HARNESS_TOOLS)


def test_repo_agent_files_follow_policy(engine):
    assert check_agents(engine.pipeline, ROOT_DIR / ".github" / "agents", ROOT_DIR / ".vscode" / "mcp.json") == []


def test_dashboard_workflow_shows_every_pipeline_stage(engine):
    # A stage missing from STEPS has no tab, so its approval card cannot be reached.
    steps = (ROOT_DIR / "ui" / "src" / "Workflow.tsx").read_text(encoding="utf-8")
    steps = steps[steps.index("export const STEPS"):steps.index("];", steps.index("export const STEPS"))]
    missing = [s.id for s in engine.pipeline.stages if f'"{s.id}"' not in steps]
    assert missing == []


def test_agent_lint_flags_extra_tools_and_unknown_servers(engine, tmp_path: Path):
    agents = tmp_path / "agents"
    agents.mkdir()
    for name in engine.pipeline.agents:
        (agents / f"{name}.agent.md").write_text("---\ntools: ['buildroom/*']\n---\nBody\n", encoding="utf-8")
    (agents / "reviewer.agent.md").write_text("---\ntools: ['buildroom/*', 'edit', 'github/*']\n---\n", encoding="utf-8")
    mcp_json = tmp_path / "mcp.json"
    mcp_json.write_text('{\n  // comment\n  "servers": {"buildroom": {"url": "http://x//mcp"}}\n}', encoding="utf-8")
    problems = check_agents(engine.pipeline, agents, mcp_json)
    assert any("reviewer" in p and "'edit'" in p for p in problems)
    assert any("reviewer" in p and "github" in p for p in problems)
    assert any("not defined in" in p for p in problems)  # e.g. atlassian-mcp-server missing from mcp.json
    assert read_frontmatter_tools(agents / "reviewer.agent.md") == ["buildroom/*", "edit", "github/*"]
