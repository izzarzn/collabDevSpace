"""Rules that keep each feature small and clear: the scope check, spec and plan limits."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .pipeline import CHECKLIST_ITEMS, ScopeRules
from .policy import HarnessError

AC_ID = re.compile(r"^AC-\d+$")


class Question(BaseModel):
    id: str = Field(min_length=1, max_length=20)
    text: str = Field(min_length=5, max_length=500)
    checklist_item: str
    options: list[str] = Field(min_length=2, max_length=6)
    recommended: str

    @field_validator("checklist_item")
    @classmethod
    def _known_item(cls, v: str) -> str:
        if v not in CHECKLIST_ITEMS:
            raise ValueError(f"checklist_item must be one of {', '.join(CHECKLIST_ITEMS)}")
        return v


class ScopeDecision(BaseModel):
    decision: Literal["proceed", "ask", "slice", "assume"]
    round: int
    missing: list[str]
    message: str
    questions: list[Question] = Field(default_factory=list)


def assess_scope(
    checklist: dict[str, bool], questions: list[Question], rounds_used: int, rules: ScopeRules
) -> ScopeDecision:
    """Decide what the Scoper must do next.

    - proceed: the idea is clear and small enough.
    - slice:   the idea is too big; ask the builder to pick one slice (counts as a round).
    - ask:     required information is missing; ask the given questions (max per round).
    - assume:  question rounds are used up; continue with the recommended answers,
               recorded as assumptions.
    """
    unknown = set(checklist) - set(CHECKLIST_ITEMS)
    if unknown:
        raise HarnessError(f"Unknown checklist items: {sorted(unknown)}. Use: {', '.join(CHECKLIST_ITEMS)}.")
    missing = [item for item in CHECKLIST_ITEMS if not checklist.get(item, False)]
    blocking = [item for item in missing if item in rules.required_checks or item == "size"]
    this_round = rounds_used + 1

    if not blocking:
        return ScopeDecision(
            decision="proceed", round=rounds_used, missing=missing,
            message="Scope is clear. Record any non-blocking gaps as assumptions in the spec, then write the spec.",
        )

    if rounds_used >= rules.max_question_rounds:
        return ScopeDecision(
            decision="assume", round=rounds_used, missing=missing,
            message=(
                "Question rounds are used up. Do not ask again. Use the recommended answers for the open items, "
                "call record_clarifications with them as assumptions, then write the spec."
            ),
        )

    if not questions:
        raise HarnessError(
            f"Scope is not clear (missing: {', '.join(blocking)}). Provide 1-{rules.max_questions_per_round} "
            "multiple-choice questions, each with a recommended option."
        )
    if len(questions) > rules.max_questions_per_round:
        raise HarnessError(f"Too many questions: max {rules.max_questions_per_round} per round.")
    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise HarnessError("Question ids must be unique.")
    for q in questions:
        if q.recommended not in q.options:
            raise HarnessError(f"Question '{q.id}': recommended answer must be one of its options.")
    uncovered = [item for item in blocking if item not in {q.checklist_item for q in questions}]
    if uncovered:
        raise HarnessError(f"Add questions for the blocking items: {', '.join(uncovered)}.")

    if "size" in blocking:
        return ScopeDecision(
            decision="slice", round=this_round, missing=missing, questions=questions,
            message=(
                "The idea is too big. Ask the builder these questions (offer 2-4 slices, recommend the smallest "
                "useful one), wait for the answers, call record_clarifications, then assess again."
            ),
        )
    return ScopeDecision(
        decision="ask", round=this_round, missing=missing, questions=questions,
        message=(
            "Ask the builder these questions as a numbered multiple-choice list with the recommended option marked. "
            "Wait for the answers, call record_clarifications, then assess again."
        ),
    )


class AcceptanceCriterion(BaseModel):
    id: str
    text: str = Field(min_length=5, max_length=1000)
    ui: bool = Field(False, description="true when a user checks this criterion in a web page (the Reviewer "
                                        "then walks through it in a browser)")

    @field_validator("id")
    @classmethod
    def _id_format(cls, v: str) -> str:
        if not AC_ID.match(v):
            raise ValueError("acceptance criterion id must look like AC-1")
        return v


class Task(BaseModel):
    id: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=3, max_length=300)
    ac_ids: list[str] = Field(min_length=1)


class Analysis(BaseModel):
    """Result of /speckit.analyze: the read-only consistency check of spec, plan, tasks and constitution."""
    critical: int = Field(ge=0, description="Number of CRITICAL findings (constitution conflicts are CRITICAL)")
    high: int = Field(0, ge=0, description="Number of HIGH findings")
    constitution_ok: bool = Field(description="The plan and tasks do not conflict with the constitution")
    summary: str = Field("", max_length=2000, description="One-paragraph summary of the findings")


def validate_spec(criteria: list[AcceptanceCriterion], rules: ScopeRules) -> None:
    if not criteria:
        raise HarnessError("The spec needs at least one acceptance criterion.")
    if len(criteria) > rules.max_acceptance_criteria:
        raise HarnessError(
            f"Too big: {len(criteria)} acceptance criteria (max {rules.max_acceptance_criteria}). "
            "Split the idea into slices and build the first slice only."
        )
    ids = [c.id for c in criteria]
    if len(ids) != len(set(ids)):
        raise HarnessError("Acceptance criterion ids must be unique.")


def validate_plan(tasks: list[Task], ac_ids: list[str], rules: ScopeRules) -> None:
    if not tasks:
        raise HarnessError("The plan needs at least one task.")
    if len(tasks) > rules.max_tasks:
        raise HarnessError(f"Too many tasks: {len(tasks)} (max {rules.max_tasks}). Simplify the plan or slice the spec.")
    task_ids = [t.id for t in tasks]
    if len(task_ids) != len(set(task_ids)):
        raise HarnessError("Task ids must be unique.")
    known = set(ac_ids)
    for t in tasks:
        unknown = [a for a in t.ac_ids if a not in known]
        if unknown:
            raise HarnessError(f"Task '{t.id}' links unknown acceptance criteria: {unknown}.")
    covered = {a for t in tasks for a in t.ac_ids}
    uncovered = [a for a in ac_ids if a not in covered]
    if uncovered:
        raise HarnessError(f"Every acceptance criterion needs a task. Not covered: {uncovered}.")


def validate_repo_path(path: str) -> str:
    """Paths reported by agents must be relative paths inside the repo."""
    p = path.replace("\\", "/").strip()
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p) or ".." in p.split("/"):
        raise HarnessError(f"'{path}' must be a relative path inside the repo.")
    return p
