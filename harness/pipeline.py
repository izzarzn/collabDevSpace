"""Loads and validates pipeline.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

Requirement = Literal["repo_profile", "scope_ready", "spec", "plan", "checks_passed", "review_passed", "pull_request"]
Permission = Literal[
    "view", "comment", "start_run", "request_change", "resume_run", "approve_gate", "approve_release"
]
CHECKLIST_ITEMS = ("who", "what", "where", "data", "rules", "done", "size")


class StageDef(BaseModel):
    id: str
    title: str
    agent: str | None = None
    gate: bool = False
    permission: Permission | None = None
    on_reject: str | None = None
    requires: list[Requirement] = Field(default_factory=list)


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
    optional: list[str] = Field(default_factory=lambda: ["lint", "secrets"])


class Pipeline(BaseModel):
    name: str
    stages: list[StageDef]
    change_request_stage: str
    scope: ScopeRules = ScopeRules()
    checks: CheckRules = CheckRules()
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
        if self.change_request_stage not in ids or self.stage(self.change_request_stage).gate:
            raise ValueError("change_request_stage must be a non-gate stage")
        for item in self.scope.required_checks:
            if item not in CHECKLIST_ITEMS:
                raise ValueError(f"unknown scope check '{item}'")
        return self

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
