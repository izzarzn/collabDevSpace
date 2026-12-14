"""MCP tools that the Copilot agents call. These are the only way agents can move a build forward."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from .cache import JsonCache
from .checks import Capture, run_checks
from .config import Settings
from .graph_context import (GraphClient, GraphError, GraphStale, SourceCheck, StdioGraphClient, graph_db, idea_key,
                            retrieve, root_cause)
from .policy import HarnessError, Member, mask_secrets
from .preview import PreviewServer
from .repo import SAFE_SHA, capture_changed_files, detect_profile, sync_workspace, validate_repo_url
from .run_store import RunStore
from .scope import AcceptanceCriterion, Analysis, Question, Task
from .workflow import ACTIVE, MAX_TRIAGE_ITEMS, TRIAGE, WAITING, Engine, current, versions

log = logging.getLogger("buildroom.mcp")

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


class UiStep(BaseModel):
    action: Literal["navigate", "click", "type", "press", "select", "check", "hover", "wait"]
    target: str = Field("", max_length=200, description="URL, element as named in browser_snapshot, or key")
    value: str = Field("", max_length=200, description="Typed text or chosen option (synthetic data only)")


class UiEvidence(BaseModel):
    ac_id: str = Field(max_length=20, description="Acceptance criterion id from the spec, e.g. AC-1")
    method: Literal["observed", "code_read"] = Field(
        description="observed: walked through in a real browser (Playwright MCP); code_read: judged from code and "
                    "tests (a UI criterion then needs blocked_reason)")
    result: Literal["pass", "fail"]
    note: str = Field("", max_length=300, description="What was checked or seen, one line")
    url: str = Field("", max_length=500, description="observed: page checked, the get_ui_preview link (or a page "
                                                    "under it), or http://localhost:<port>/... when no preview exists")
    steps: list[UiStep] = Field(default_factory=list, max_length=20,
                                description="observed: the browser actions in order")
    expected: str = Field("", max_length=300, description="What the criterion says the page should show")
    observed: str = Field("", max_length=300, description="observed: what the page showed (from browser_snapshot)")
    console_errors: list[Annotated[str, Field(max_length=300)]] = Field(
        default_factory=list, max_length=10, description="Errors from browser_console_messages, if any")
    blocked_reason: str = Field("", max_length=300, description="code_read on a UI criterion: why the UI could "
                                                               "not be opened (escalates the run)")


class ScanResult(BaseModel):
    type: Literal["open_source", "code"] = Field(description="open_source: dependency scan; code: SAST scan")
    status: Literal["completed", "failed"] = Field(description="failed: auth error, download prompt or scanner error")
    error: str = Field("", max_length=500, description="Scanner error when failed (never keys or tokens)")
    duration_s: float | None = Field(None, ge=0, le=86_400, description="Seconds the KODEM command ran (stopwatch)")


class Finding(BaseModel):
    scan: Literal["open_source", "code"]
    severity: Literal["critical", "high", "medium"]
    id: str = Field(min_length=1, max_length=120, description="CVE id for dependencies, rule id for SAST")
    package: str = Field("", max_length=200, description="Dependency findings: package name")
    version: str = Field("", max_length=60, description="Dependency findings: installed version")
    fixed_version: str = Field("", max_length=60, description="Dependency findings: recommended fixed version")
    file: str = Field("", max_length=300, description="SAST findings: repo-relative file")
    line: int | None = Field(None, ge=0, description="SAST findings: line")
    fix: str = Field("", max_length=300, description="Suggested fix, one line")


MAX_FINDINGS = 500
MAX_SCAN_REPORT_CHARS = 200_000


class ContextFile(BaseModel):
    path: str = Field(max_length=300, description="Repo-relative path, e.g. src/app.js")
    why: str = Field("", max_length=200, description="Why it matters for the idea (one short phrase)")


class FeedbackRoute(BaseModel):
    item_id: int = Field(ge=1, description="Item id from context.triage.items")
    level: Literal["scope", "tasks", "code"] = Field(
        description="scope: acceptance criteria or feature boundaries change (spec); tasks: the plan or tasks "
                    "change, the criteria stay (plan); code: the implementation must change (build)")
    reason: str = Field(min_length=3, max_length=300, description="Why this level, one line")


def _masked(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return mask_secrets(value, secrets)
    if isinstance(value, list):
        return [_masked(v, secrets) for v in value]
    if isinstance(value, dict):
        return {k: _masked(v, secrets) for k, v in value.items()}
    return value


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


def create_mcp(engine: Engine, settings: Settings, run_store: RunStore | None = None,
               graph_client: GraphClient | None = None, previews: PreviewServer | None = None) -> MCPServer:
    server = MCPServer(name="buildroom", title="Build Room", instructions=INSTRUCTIONS, version="0.1.0")
    mcp = _ToolRegistry(server)
    locks: dict[str, asyncio.Lock] = {}
    # Shared with the dashboard so links handed to agents are the same ones the preview route serves.
    previews = previews or (PreviewServer(settings.workspaces_dir) if settings else None)
    # Confirmed feature contexts by (repo, base commit, idea): a rerun of the same idea skips the graph and search.
    # Both stay None without settings (create_mcp is also used only to list the tools).
    feature_cache = JsonCache(settings.cache_dir, "feature_context") if settings else None
    graph = graph_client or (StdioGraphClient(settings.kg_command) if settings and settings.kg_command else None)
    graph_locks: dict[str, asyncio.Lock] = {}  # one graph database per repo, one writer at a time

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

    def run_summary(run: dict[str, Any]) -> dict[str, Any]:
        return {k: run[k] for k in ("id", "title", "owner", "status", "current_stage", "branch", "updated_at")}

    @mcp.tool()
    def list_runs(ctx: Context, only_mine: bool = True) -> list[dict[str, Any]]:
        """List builds (to find one to resume after a restart)."""
        member = _member(ctx)
        return [run_summary(r) for r in engine.store.list_runs(owner=member.name if only_mine else None)]

    @mcp.tool()
    async def wait_for_work(ctx: Context, timeout_seconds: int = 45,
                            skip_run_ids: list[str] | None = None) -> dict[str, Any]:
        """Watch mode: wait until one of your builds needs an agent (status active, or triage for the triage agent)
        and return the oldest
        one. Runs waiting for approval, escalated, paused, completed or terminated (cancelled) are not returned;
        waiting, escalated and paused runs come back once a human approves, rejects or resumes them. skip_run_ids:
        runs to leave alone for now. Runs whose scope questions are still unanswered are listed in waiting_answers
        and come back once the answers are recorded (for example on the dashboard). When run is null, call it again."""
        member = _member(ctx)
        skip = set((skip_run_ids or [])[:100])
        deadline = anyio.current_time() + max(1, min(timeout_seconds, 55))

        def needs_answers(r: dict[str, Any]) -> bool:
            return (r["status"] == ACTIVE and r["current_stage"] == "scope"
                    and bool(r["data"].get("scope", {}).get("open_questions")))

        while True:
            runs = engine.store.owner_runs_in_status(member.name, (ACTIVE, TRIAGE, WAITING))
            ready = [r for r in runs if r["status"] in (ACTIVE, TRIAGE) and r["id"] not in skip
                     and not needs_answers(r)]
            remaining = deadline - anyio.current_time()
            if ready or remaining <= 0:
                break
            await anyio.sleep(min(2, remaining))
        waiting = [r["id"] for r in runs if r["status"] == WAITING]
        answers = [r["id"] for r in runs if needs_answers(r)]
        if not ready:
            return {"run": None, "queued": 0, "waiting_approval": waiting, "waiting_answers": answers,
                    "next_step": "No build needs an agent right now. Call wait_for_work again."}
        run = ready[0]
        return {"run": run_summary(run), "queued": len(ready) - 1, "waiting_approval": waiting,
                "waiting_answers": answers,
                "next_step": f"Call get_run for {run['id']} and drive it with the main loop until it waits for "
                             "approval, escalates or completes, then call wait_for_work again."}

    @mcp.tool()
    async def scan_repo(run_id: str, ctx: Context) -> dict[str, Any]:
        """Clone the repo on the Build Room server and detect its stack, build/test/lint commands and
        Spec Kit setup (spec_kit)."""
        member = _member(ctx)
        run = owned_run(member, run_id)
        with policy(member, run_id, "scan_repo"):
            engine.scan_context(run_id)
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

    async def lookup_graph(run: dict[str, Any], base_sha: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """Ask the Knowledge Graph; any failure becomes a status with a safe reason so the scout can fall back."""
        if graph is None:
            return None, {"status": "disabled", "reason": "no Knowledge Graph is configured (BUILDROOM_KG_COMMAND)"}
        db = graph_db(settings.cache_dir, run["repo_url"])
        timeout = settings.kg_timeout_seconds
        try:
            async with graph_locks.setdefault(str(db), asyncio.Lock()):
                with anyio.fail_after(timeout):
                    return await retrieve(graph, settings.workspaces_dir / run["id"], db, base_sha, run["idea"])
        except Exception as group:  # noqa: BLE001 - the graph is optional; never fail the stage because of it
            e = root_cause(group)
        if isinstance(e, GraphStale):
            return None, {"status": "stale", "reason": str(e)}
        if isinstance(e, TimeoutError):
            return None, {"status": "unavailable", "reason": f"the graph did not answer within {timeout}s"}
        if isinstance(e, GraphError):
            return None, {"status": "unavailable", "reason": mask_secrets(str(e), settings.secret_values())}
        log.warning("Knowledge Graph lookup for %s failed: %s", run["id"], type(e).__name__)
        return None, {"status": "unavailable", "reason": f"the graph server failed ({type(e).__name__})"}

    @mcp.tool()
    async def retrieve_feature_context(run_id: str, ctx: Context) -> dict[str, Any]:
        """Ask the Repository Knowledge Graph which files, classes, functions, endpoints, dependencies, callers
        and tests relate to the idea, checked against the source at the scanned commit. Call it after scan_repo
        and before reading source files. Open only the returned line ranges to confirm them, then call
        save_feature_context. If graph.status is not ok/cache/reused, find the files with search as before."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "retrieve_feature_context"):
            run = engine.feature_context_run(run_id)
            base_sha = run["data"]["repo_profile"]["base_sha"]
            earlier = run["data"].get("feature_context_candidate") or {}
            cached = feature_cache.get(run["repo_url"], base_sha, idea_key(run["idea"]))
            if earlier.get("base_sha") == base_sha and earlier.get("context"):
                # Asked again in the same run (retry, resume): never query or scan twice.
                context, info = earlier["context"], {**earlier["graph"], "status": "reused"}
            elif cached and cached.get("files"):
                # The same idea on the same commit was confirmed by an earlier run.
                context = {k: cached[k] for k in ("files", "tests", "endpoints", "links") if k in cached}
                info = {"status": "cache", "reused_from": cached.get("run_id") or "cache",
                        "files_discovered": len(context["files"]), "files_verified": len(context["files"])}
            else:
                context, info = await lookup_graph(run, base_sha)
            engine.record_feature_candidate(member, run_id, context, info)
            graph_info = {k: info[k] for k in ("status", "reason", "latency_ms", "reused_from") if k in info}
            if context:
                next_step = ("Open only these files at the given line ranges and confirm them: the source is the "
                             "truth, the graph is a hint. Then call save_feature_context with relevant_files (what "
                             "matters for the idea, plus anything you found by search) and inspected_files (every "
                             "file you opened).")
            else:
                next_step = (f"Knowledge Graph not used ({graph_info.get('reason', info['status'])}). Find the "
                             "area with search as before (2-3 source files, 1-2 test files), then call "
                             "save_feature_context with what you found.")
            return tracked(run_id, {"graph": graph_info, "feature_context": context, "next_step": next_step})

    @mcp.tool()
    def save_feature_context(run_id: str, relevant_files: list[ContextFile], inspected_files: list[str],
                             ctx: Context, notes: str = "") -> dict[str, Any]:
        """Record the confirmed feature context that the Scoper, Planner and Builder reuse instead of searching
        the repo again. relevant_files: 1-15 files that matter for the idea (from retrieve_feature_context and/or
        your own search), each with a short why. inspected_files: every file you actually opened. Paths are
        repo-relative and must exist at the scanned commit."""
        member = _member(ctx)
        run = owned_run(member, run_id)
        with policy(member, run_id, "save_feature_context"):
            check = SourceCheck(settings.workspaces_dir / run_id)
            paths = [f.path for f in relevant_files] + list(inspected_files)
            missing = [p for p in paths if check.path(p) is None]
            if missing:
                raise HarnessError("These paths are not files in the repo at the scanned commit: "
                                   f"{', '.join(repr(p[:120]) for p in missing[:5])}. Use repo-relative paths.")
            relevant = [{"path": check.path(f.path), "why": mask_secrets(f.why, settings.secret_values())}
                        for f in relevant_files]
            inspected = [check.path(p) for p in inspected_files]
            context = engine.save_feature_context(member, run_id, relevant, inspected,
                                                  mask_secrets(notes, settings.secret_values()))
            feature_cache.put({**{k: v for k, v in context.items() if k != "metrics"}, "run_id": run_id},
                              run["repo_url"], context["base_sha"], idea_key(run["idea"]))
            return tracked(run_id, {"source": context["source"], "files": len(context["files"]),
                                    "next_step": engine.agent_view(run_id, "status")["next_step"]})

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
        """Wait while a human decides at an approval gate.
        Call again while status is still waiting_approval."""
        member = _member(ctx)
        with policy(member, run_id, "wait_for_approval"):
            deadline = anyio.current_time() + max(5, min(timeout_seconds, 55))
            while True:
                state = engine.approval_status(run_id)
                if state["status"] != WAITING or anyio.current_time() >= deadline:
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
                scanned = list((run["data"]["repo_profile"].get("commands") or {}))

                def on_event(kind: str, payload: dict[str, Any]) -> None:
                    engine.record_check_event(member, run_id, kind, payload)

                def should_stop() -> bool:
                    current_run = engine.store.get_run(run_id)
                    return not current_run or current_run["status"] != ACTIVE

                outcome = await anyio.to_thread.run_sync(
                    functools.partial(run_checks, dest, profile, engine.pipeline.checks, settings.secret_values(),
                                      capture, scanned_commands=scanned, on_event=on_event, should_stop=should_stop)
                )
                if outcome.get("stopped"):
                    raise HarnessError("Checks stopped: " + engine.guidance(engine.store.get_run(run_id)))
                return tracked(run_id, engine.record_checks(member, run_id, sha, outcome))

    @mcp.tool()
    def submit_security_scan(run_id: str, target: Literal["baseline", "change"], commit_sha: str,
                             scans: list[ScanResult], ctx: Context, findings: list[Finding] | None = None,
                             report: str = "") -> dict[str, Any]:
        """Record the KODEM scans of one commit. target='baseline': the run's base commit (once per run);
        target='change': the commit whose quality checks passed. Report every scan and every finding
        (critical, high, medium). report: the scanner's summary output (no keys or tokens).
        New findings at the blocking severities fail; a scan that could not run escalates the run."""
        member = _member(ctx)
        run = owned_run(member, run_id)
        with policy(member, run_id, "submit_security_scan"):
            sha = commit_sha.strip().lower()
            if not SAFE_SHA.match(sha):
                raise HarnessError(f"Invalid commit sha '{commit_sha}'.")
            findings = findings or []
            if len(findings) > MAX_FINDINGS:
                raise HarnessError(f"Too many findings ({len(findings)}). Report at most {MAX_FINDINGS}.")
            artifact_ref = None
            if run_store and report.strip():
                name = ("security-baseline.txt" if target == "baseline"
                        else f"security-{len(versions(run['data'], 'security')) + 1}.txt")
                artifact_ref = run_store.write_artifact(run_id, name, report[:MAX_SCAN_REPORT_CHARS])
            return tracked(run_id, engine.submit_security_scan(
                member, run_id, target, sha, [s.model_dump() for s in scans], [f.model_dump() for f in findings],
                artifact_ref))

    @mcp.tool()
    async def submit_ui_check(run_id: str, commit_sha: str, ctx: Context,
                              results: list[UiEvidence] | None = None) -> dict[str, Any]:
        """Record the Builder's local UI check of a pushed commit; call it after every push, also when no UI file
        changed. The harness reads the commit's diff: without UI file changes it passes. With them, every ui: true
        criterion must be walked through with the Playwright MCP on http://localhost:<port> (method observed, url,
        steps, expected, observed, console_errors, result). A failure keeps the build here; UI changes without
        ui: true criteria go back to the spec; a code_read with blocked_reason escalates."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "submit_ui_check"):
            sha = commit_sha.strip().lower()
            if not SAFE_SHA.match(sha):
                raise HarnessError(f"Invalid commit sha '{commit_sha}'.")
            lock = locks.setdefault(run_id, asyncio.Lock())
            async with lock:
                run = engine.checks_context(run_id, "ui_checked")
                dest = settings.workspaces_dir / run_id
                sha = await anyio.to_thread.run_sync(
                    sync_workspace, run["repo_url"], dest, run["branch"], settings.git_token, sha)
                base = run["data"]["repo_profile"].get("base_sha") or f"origin/{run['base_branch']}"
                changed = await anyio.to_thread.run_sync(capture_changed_files, dest, base, sha)
            evidence = [_masked(e.model_dump(), settings.secret_values()) for e in results or []]
            return tracked(run_id, engine.record_ui_check(member, run_id, sha, changed, evidence))

    @mcp.tool()
    def get_ui_preview(run_id: str, ctx: Context) -> dict[str, Any]:
        """Link to the UI built from the commit that passed the quality checks (sandboxed, read-only, expires in an
        hour). Open it with the Playwright MCP to walk through the UI acceptance criteria. When available is false,
        reason says why: start the app locally instead, or set blocked_reason."""
        member = _member(ctx)
        run = owned_run(member, run_id)
        with policy(member, run_id, "get_ui_preview"):
            info = previews.info(run, current(run["data"], "checks"))
            if info.get("available"):
                base = settings.public_url + info["url"]
                info = {**info, "url": base + info["entry"], "base_url": base}
            return tracked(run_id, info)

    @mcp.tool()
    def submit_review(run_id: str, checklist: ReviewChecklist, ctx: Context,
                      findings: list[str] | None = None, ui_evidence: list[UiEvidence] | None = None) -> dict[str, Any]:
        """Record the review result. Any false item, or any failed ui_evidence entry, hands the findings to triage,
        which sends the build back to spec, plan or build. ui_evidence: one entry per UI acceptance criterion you
        checked."""
        member = _member(ctx)
        run = owned_run(member, run_id)
        with policy(member, run_id, "submit_review"):
            sha = (current(run["data"], "checks") or {}).get("sha")
            evidence = []
            for e in ui_evidence or []:
                item = _masked(e.model_dump(), settings.secret_values())
                if item["url"]:
                    item["source"], item["url"] = previews.evidence_url(item["url"], run_id, sha)
                evidence.append(item)
            return tracked(run_id, engine.submit_review(member, run_id, checklist.model_dump(), findings or [],
                                                        evidence))

    @mcp.tool()
    def route_feedback(run_id: str, triage_id: str,
                       routes: Annotated[list[FeedbackRoute], Field(max_length=MAX_TRIAGE_ITEMS)],
                       ctx: Context) -> dict[str, Any]:
        """Triage only: give every item in context.triage.items a level (scope, tasks or code) in one call.
        The build goes back to the earliest of those stages; feedback for a later stage waits there.
        Safe to retry with the same triage_id."""
        member = _member(ctx)
        owned_run(member, run_id)
        with policy(member, run_id, "route_feedback"):
            return tracked(run_id, engine.route_feedback(member, run_id, triage_id,
                                                         [r.model_dump() for r in routes]))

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
        if not engine.escalate(member, run_id, reason):
            run = engine.store.get_run(run_id)
            if run["status"] == "escalated":
                return tracked(run_id, "Already escalated. Stop working on this build until a human resumes it.")
            return tracked(run_id, f"Not escalated: the run is '{run['status']}'. {engine.guidance(run)}")
        return tracked(run_id, "Escalated. Stop working on this build until a human resumes it.")

    return server
