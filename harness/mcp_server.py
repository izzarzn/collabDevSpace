"""MCP tools that the Copilot agents call. These are the only way agents can move a build forward."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Literal

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from .checks import Capture, run_checks
from .config import Settings
from .policy import HarnessError, Member
from .repo import detect_profile, sync_workspace, validate_repo_url
from .run_store import RunStore
from .scope import AcceptanceCriterion, Analysis, Question, Task
from .workflow import Engine, versions

INSTRUCTIONS = """Build Room harness. Every feature build is a run that moves through fixed stages.
Always call get_run first and follow its next_step. Only call the tools in policy.allowed_tools:
other calls are blocked, and repeated rejected calls or an exhausted tool budget escalate the run.
Never skip stages or approvals. You cannot approve gates, merge, or push to the default branch: humans do that.
Keep sessions small: get_run returns only what the current stage needs; stop when you see budget_warning."""


class Answer(BaseModel):
    question_id: str
    answer: str = Field(max_length=1000)


class ReviewChecklist(BaseModel):
    acceptance_criteria_tested: bool = Field(description="Every acceptance criterion has a passing automated test")
    conventions_followed: bool = Field(description="Code follows the repo's conventions and structure")
    security_ok: bool = Field(description="No OWASP Top 10 issues: input validation, injection, authz, XSS, etc.")
    no_secrets: bool = Field(description="No credentials, tokens or real personal data in the change")


def _member(ctx: Context) -> Member:
    request = ctx.request_context.request
    member = getattr(getattr(request, "state", None), "member", None) if request is not None else None
    if member is None and request is not None:
        member = request.scope.get("state", {}).get("member")
    if not isinstance(member, Member):
        raise HarnessError("Not authenticated.")
    return member


def _readable_errors(fn: Callable) -> Callable:
    """Harness rule violations must reach the agent with their message (what to do next).
    The MCP library hides the text of unexpected exceptions, so they are re-raised as ToolError."""
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except HarnessError as e:
                raise ToolError(str(e)) from e
        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except HarnessError as e:
            raise ToolError(str(e)) from e
    return wrapper


class _ToolRegistry:
    """Registers every Build Room tool with readable errors."""

    def __init__(self, server: MCPServer):
        self.server = server

    def tool(self) -> Callable[[Callable], Any]:
        return lambda fn: self.server.tool()(_readable_errors(fn))


def create_mcp(engine: Engine, settings: Settings, run_store: RunStore | None = None) -> MCPServer:
    server = MCPServer(name="buildroom", title="Build Room", instructions=INSTRUCTIONS, version="0.1.0")
    mcp = _ToolRegistry(server)
    locks: dict[str, asyncio.Lock] = {}

    def owned_run(member: Member, run_id: str) -> dict[str, Any]:
        run = engine.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        if run["owner"] != member.name:
            engine._deny(member, "act on another member's build", f"Run '{run_id}' belongs to {run['owner']}.", run_id)
        return run

    @contextmanager
    def policy(member: Member, run_id: str, tool: str) -> Iterator[None]:
        """Stage tool allow-list, tool budget and consecutive-error limit around one tool call."""
        try:
            engine.guard_tool(member, run_id, tool)
            yield
        except HarnessError as e:
            if engine.note_tool_error(member, run_id, tool, str(e)):
                raise HarnessError(f"{e} Too many rejected calls in a row: the run is escalated. "
                                   "Stop and tell the user.") from e
            raise
        else:
            engine.note_tool_success(run_id)

    def tracked(run_id: str, result: Any) -> Any:
        """Record the response size in the run's usage and add a budget warning when the stage budget is
        almost used up."""
        warning = engine.record_usage(run_id, len(json.dumps(result, default=str)))
        if warning and isinstance(result, dict):
            return {**result, "budget_warning": warning}
        return result

    @mcp.tool()
    def start_run(title: str, idea: str, repo_url: str, ctx: Context, base_branch: str = "main",
                  client_key: str | None = None) -> dict[str, Any]:
        """Start a new feature build. repo_url is the HTTPS URL of the GitHub repo.
        client_key makes the call safe to retry (the same key returns the same run)."""
        member = _member(ctx)
        run = engine.start_run(member, title, idea, validate_repo_url(repo_url), base_branch, client_key)
        return tracked(run["id"], engine.agent_view(run["id"], "status"))

    @mcp.tool()
    def get_run(run_id: str, ctx: Context, detail: Literal["status", "stage", "full"] = "stage") -> dict[str, Any]:
        """Current state of a build: stage, status, missing requirements, pending approval, next_step and
        policy (allowed_tools, Spec Kit commands, feature_dir, tool budget).
        detail='status' (just the state, for the Conductor loop), 'stage' (default: adds only the data the
        current stage needs, in 'context') or 'full' (everything; large, use only when something is missing)."""
        member = _member(ctx)
        with policy(member, run_id, "get_run"):
            return tracked(run_id, engine.agent_view(run_id, detail))

    @mcp.tool()
    def list_runs(ctx: Context, only_mine: bool = True) -> list[dict[str, Any]]:
        """List builds (to find one to resume after a restart)."""
        member = _member(ctx)
        return [
            {k: r[k] for k in ("id", "title", "owner", "status", "current_stage", "branch", "updated_at")}
            for r in engine.store.list_runs() if not only_mine or r["owner"] == member.name
        ]

    @mcp.tool()
    async def scan_repo(run_id: str, ctx: Context) -> dict[str, Any]:
        """Clone the repo on the Build Room server and detect its stack, build/test/lint commands and
        Spec Kit setup (spec_kit)."""
        member = _member(ctx)
        run = owned_run(member, run_id)
        with policy(member, run_id, "scan_repo"):
            dest = settings.workspaces_dir / run_id
            sha = await anyio.to_thread.run_sync(sync_workspace, run["repo_url"], dest, run["base_branch"],
                                                 settings.git_token)
            profile = await anyio.to_thread.run_sync(detect_profile, dest)
            engine.save_repo_profile(member, run_id, profile, sha)
            return tracked(run_id, {"profile": profile, "base_sha": sha,
                                    "next_step": engine.agent_view(run_id, "status")["next_step"]})

    @mcp.tool()
    def save_conventions(run_id: str, summary: str, ctx: Context) -> dict[str, Any]:
        """Record the repo's conventions (naming, folder layout, test style, constitution principles)."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "save_conventions"):
            engine.save_conventions(member, run_id, summary)
            return tracked(run_id, {"next_step": engine.agent_view(run_id, "status")["next_step"]})

    @mcp.tool()
    def assess_scope(run_id: str, checklist: dict[str, bool], ctx: Context,
                     questions: list[Question] | None = None) -> dict[str, Any]:
        """Score the idea on the 7-point checklist (who, what, where, data, rules, done, size: true = clear).
        If required items are unclear, include 1-5 multiple-choice questions, each with a recommended option.
        Returns the decision: proceed, ask, slice or assume."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "assess_scope"):
            return tracked(run_id, engine.assess(member, run_id, checklist, questions or []))

    @mcp.tool()
    def record_clarifications(run_id: str, ctx: Context, answers: list[Answer] | None = None,
                              assumptions: list[str] | None = None) -> dict[str, Any]:
        """Save the builder's answers and any assumptions (recommended answers used without asking)."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "record_clarifications"):
            return tracked(run_id, engine.record_clarifications(
                member, run_id, [a.model_dump() for a in answers or []], assumptions or []
            ))

    @mcp.tool()
    def submit_spec(run_id: str, spec_path: str, acceptance_criteria: list[AcceptanceCriterion],
                    ctx: Context, open_clarifications: int = 0) -> dict[str, Any]:
        """Register the Spec Kit spec (<feature_dir>/spec.md) and its acceptance criteria (ids AC-1, AC-2...).
        open_clarifications = number of [NEEDS CLARIFICATION] markers still in the spec."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "submit_spec"):
            return tracked(run_id, engine.submit_spec(member, run_id, spec_path, acceptance_criteria,
                                                      open_clarifications))

    @mcp.tool()
    def submit_plan(run_id: str, plan_path: str, tasks: list[Task], ctx: Context, tasks_path: str | None = None,
                    analysis: Analysis | None = None) -> dict[str, Any]:
        """Register the Spec Kit plan (<feature_dir>/plan.md), tasks file (<feature_dir>/tasks.md), its tasks and
        the /speckit.analyze result. Every task links to acceptance criteria and every acceptance criterion
        must be covered by a task."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "submit_plan"):
            return tracked(run_id, engine.submit_plan(member, run_id, plan_path, tasks, tasks_path, analysis))

    @mcp.tool()
    def advance_stage(run_id: str, from_stage: str, ctx: Context, summary: str = "") -> dict[str, Any]:
        """Finish the current stage and move to the next one. Safe to retry."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "advance_stage"):
            return tracked(run_id, engine.advance(member, run_id, from_stage, summary))

    @mcp.tool()
    async def wait_for_approval(run_id: str, ctx: Context, timeout_seconds: int = 45) -> dict[str, Any]:
        """Wait while a human decides at an approval gate. Call again while status is still waiting_approval."""
        member = _member(ctx)
        with policy(member, run_id, "wait_for_approval"):
            deadline = anyio.current_time() + max(5, min(timeout_seconds, 55))
            while True:
                state = engine.approval_status(run_id)
                if state["status"] != "waiting_approval" or anyio.current_time() >= deadline:
                    return tracked(run_id, state)
                await anyio.sleep(2)

    @mcp.tool()
    async def run_quality_checks(run_id: str, commit_sha: str, ctx: Context) -> dict[str, Any]:
        """Verify a pushed commit on the Build Room server: install, build, lint, test and secret scan.
        Failed runs use up fix attempts; when they run out the build is escalated to a human."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "run_quality_checks"):
            lock = locks.setdefault(run_id, asyncio.Lock())
            async with lock:
                run = engine.checks_context(run_id)
                dest = settings.workspaces_dir / run_id
                sha = await anyio.to_thread.run_sync(
                    sync_workspace, run["repo_url"], dest, run["branch"], settings.git_token,
                    commit_sha.strip().lower()
                )
                # Re-detect so scripts added during the build (e.g. a new "build" script) are picked up.
                fresh = await anyio.to_thread.run_sync(detect_profile, dest)
                profile = {**run["data"]["repo_profile"],
                           **{k: fresh[k] for k in ("install", "lockfile", "commands")}}
                capture = Capture(
                    run_store, run_id, len(versions(run["data"], "checks")) + 1,
                    profile.get("base_sha") or f"origin/{run['base_branch']}", sha,
                ) if run_store else None
                outcome = await anyio.to_thread.run_sync(
                    run_checks, dest, profile, engine.pipeline.checks, settings.secret_values(), capture
                )
                return tracked(run_id, engine.record_checks(member, run_id, sha, outcome))

    @mcp.tool()
    def submit_review(run_id: str, checklist: ReviewChecklist, ctx: Context,
                      findings: list[str] | None = None) -> dict[str, Any]:
        """Record the review result. Any false item sends the build back to the build stage with the findings."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "submit_review"):
            return tracked(run_id, engine.submit_review(member, run_id, checklist.model_dump(), findings or []))

    @mcp.tool()
    def record_pull_request(run_id: str, url: str, number: int, ctx: Context) -> dict[str, Any]:
        """Record the pull request for this build. Each build has exactly one pull request."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "record_pull_request"):
            return tracked(run_id, engine.record_pull_request(member, run_id, url, number))

    @mcp.tool()
    def log_progress(run_id: str, message: str, ctx: Context) -> str:
        """Post a short progress note that the team sees live (e.g. 'Writing tests for AC-2')."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "log_progress"):
            engine.note(member, run_id, message)
            return tracked(run_id, "ok")

    @mcp.tool()
    def escalate(run_id: str, reason: str, ctx: Context) -> str:
        """Stop and ask a human for help (blocked, unsure, or something unsafe was requested)."""
        member = _member(ctx)
        owned_run(member, run_id)
        engine.escalate(member, run_id, reason)
        return tracked(run_id, "Escalated. Stop working on this build until a human resumes it.")

    return server
