"""Loads and validates pipeline.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

Requirement = Literal[
    "repo_profile", "spec_kit", "scope_ready", "spec", "plan", "checks_passed", "security_passed", "review_passed",
    "pull_request",
]
Permission = Literal[
    "view", "comment", "start_run", "request_change", "resume_run", "approve_gate", "approve_release"
]
CHECKLIST_ITEMS = ("who", "what", "where", "data", "rules", "done", "size")
# Every tool the Build Room MCP server exposes. Stage allow-lists may only name these.
HARNESS_TOOLS = (
    "start_run", "get_run", "list_runs", "scan_repo", "save_conventions", "assess_scope", "record_clarifications",
    "submit_spec", "submit_plan", "advance_stage", "wait_for_approval", "run_quality_checks", "submit_security_scan",
    "submit_review", "record_pull_request", "log_progress", "escalate", "retrieve_feature_context",
    "save_feature_context",
    "wait_for_work",
)
SPECKIT_COMMANDS = ("constitution", "specify", "clarify", "plan", "tasks", "analyze", "checklist", "implement")
SCAN_TYPES = ("open_source", "code")


class StageDef(BaseModel):
    id: str
    title: str
    agent: str | None = None
    gate: bool = False
    permission: Permission | None = None
    on_reject: str | None = None
    # A gate where the approver tries the built UI (served from the checked commit) before deciding.
    preview: bool = False
    requires: list[Requirement] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    tool_budget: int | None = Field(None, ge=1)
    speckit: list[str] = Field(default_factory=list)


class ScopeRules(BaseModel):
    max_question_rounds: int = Field(2, ge=1)
    max_questions_per_round: int = Field(5, ge=1)
    max_acceptance_criteria: int = Field(5, ge=1)
    max_tasks: int = Field(8, ge=1)
    max_changed_files: int = Field(10, ge=1)
    required_checks: list[str] = Field(default_factory=lambda: ["who", "what", "where", "done"])


class CheckRules(BaseModel):
    max_retries: int = Field(3, ge=0)
    timeout_seconds: int = Field(900, ge=10)
    required: list[str] = Field(default_factory=lambda: ["build", "test"])
    required_if_detected: list[str] = Field(default_factory=lambda: ["lint", "typecheck"])
    optional: list[str] = Field(default_factory=lambda: ["secrets"])

    @model_validator(mode="after")
    def _unique(self) -> "CheckRules":
        names = [*self.required, *self.required_if_detected, *self.optional]
        if len(names) != len(set(names)):
            raise ValueError("a check may appear only once across required, required_if_detected and optional")
        return self


class SecurityRules(BaseModel):
    """KODEM scans reported with submit_security_scan."""
    scans: list[Literal["open_source", "code"]] = Field(default_factory=lambda: list(SCAN_TYPES), min_length=1)
    fail_on: list[Literal["critical", "high", "medium"]] = Field(default_factory=lambda: ["critical", "high"])
    max_rounds: int = Field(3, ge=0)


class SddRules(BaseModel):
    """Spec-Driven Development (GitHub Spec Kit) rules."""
    require_spec_kit: bool = True
    feature_dir: str = "specs/{run_id}"
    max_open_clarifications: int = Field(0, ge=0)
    require_analysis: bool = True
    max_critical_findings: int = Field(0, ge=0)

    def folder(self, run_id: str) -> str:
        return self.feature_dir.replace("{run_id}", run_id).strip("/")


class PolicyRules(BaseModel):
    always_allowed_tools: list[str] = Field(default_factory=lambda: [
        "start_run", "get_run", "list_runs", "advance_stage", "log_progress", "escalate", "wait_for_approval",
        "wait_for_work"])
    unmetered_tools: list[str] = Field(default_factory=lambda: ["escalate", "wait_for_approval", "wait_for_work"])
    default_tool_budget: int = Field(25, ge=1)
    max_consecutive_errors: int = Field(3, ge=1)
    # Keep agent sessions small and cheap.
    budget_warning_ratio: float = Field(0.8, gt=0, le=1)
    max_output_chars: int = Field(2000, ge=200)


class AgentPolicy(BaseModel):
    """Least-privilege tool set of one Copilot agent: built-in tools and MCP server names."""
    tools: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)


class Pipeline(BaseModel):
    name: str
    stages: list[StageDef]
    change_request_stage: str
    scope: ScopeRules = ScopeRules()
    checks: CheckRules = CheckRules()
    security: SecurityRules = SecurityRules()
    sdd: SddRules | None = None
    policies: PolicyRules = PolicyRules()
    agents: dict[str, AgentPolicy] = Field(default_factory=dict)
    roles: dict[str, list[Permission]]

    @model_validator(mode="after")
    def _validate(self) -> "Pipeline":
        ids = [s.id for s in self.stages]
        if len(ids) != len(set(ids)):
            raise ValueError("stage ids must be unique")
        if len(ids) < 2 or self.stages[0].gate or ids[-1] != "done":
            raise ValueError("pipeline must start with a non-gate stage and end with 'done'")
        for i, stage in enumerate(self.stages):
            if stage.gate:
                if stage.permission not in ("approve_gate", "approve_release"):
                    raise ValueError(f"gate '{stage.id}' needs permission approve_gate or approve_release")
                if stage.on_reject not in ids[:i] or self.stages[ids.index(stage.on_reject)].gate:
                    raise ValueError(f"gate '{stage.id}' on_reject must be an earlier non-gate stage")
                if stage.preview and "checks_passed" not in {r for s in self.stages[:i] for r in s.requires}:
                    raise ValueError(f"preview gate '{stage.id}' must come after the quality checks")
            elif stage.preview:
                raise ValueError(f"stage '{stage.id}': only gates can have preview")
        if self.change_request_stage not in ids or self.stage(self.change_request_stage).gate:
            raise ValueError("change_request_stage must be a non-gate stage")
        for item in self.scope.required_checks:
            if item not in CHECKLIST_ITEMS:
                raise ValueError(f"unknown scope check '{item}'")
        policy_tools = self.policies.always_allowed_tools + self.policies.unmetered_tools
        for stage in self.stages:
            for tool in stage.tools:
                if tool not in HARNESS_TOOLS:
                    raise ValueError(f"stage '{stage.id}' allows unknown tool '{tool}'")
            for command in stage.speckit:
                if command not in SPECKIT_COMMANDS:
                    raise ValueError(f"stage '{stage.id}' uses unknown Spec Kit command '{command}'")
            if self.agents and stage.agent and stage.agent not in self.agents:
                raise ValueError(f"stage '{stage.id}' agent '{stage.agent}' has no entry under 'agents'")
        for tool in policy_tools:
            if tool not in HARNESS_TOOLS:
                raise ValueError(f"policies name unknown tool '{tool}'")
        return self

    def allowed_tools(self, stage_id: str) -> list[str]:
        """Build Room tools an agent may call while the run is in this stage."""
        allowed = list(self.policies.always_allowed_tools)
        return allowed + [t for t in self.stage(stage_id).tools if t not in allowed]

    def tool_budget(self, stage_id: str) -> int:
        return self.stage(stage_id).tool_budget or self.policies.default_tool_budget

    def stage(self, stage_id: str) -> StageDef:
        for s in self.stages:
            if s.id == stage_id:
                return s
        raise KeyError(stage_id)

    def index(self, stage_id: str) -> int:
        return [s.id for s in self.stages].index(stage_id)

    def next_stage(self, stage_id: str) -> StageDef | None:
        i = self.index(stage_id)
        return self.stages[i + 1] if i + 1 < len(self.stages) else None

    def permissions(self, role: str) -> set[str]:
        return set(self.roles.get(role, []))


def load_pipeline(path: Path) -> Pipeline:
    with open(path, encoding="utf-8") as f:
        return Pipeline.model_validate(yaml.safe_load(f))
