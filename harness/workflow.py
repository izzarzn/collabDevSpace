"""The workflow engine: enforces the pipeline, gates, roles, retry limits and recovery."""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import urlsplit

from .checks import compact_results
from .checks import compact_event
from .config import Settings
from .metrics import METRICS
from .notify import Notifier
from .pipeline import REMEDIATION_LEVELS, TRIAGE_TOOL, Pipeline, StageDef
from .policy import HarnessError, Member, PermissionDenied, mask_secrets
from .preview import LOCAL_HOSTS
from .scope import (AcceptanceCriterion, Analysis, Question, Task, assess_scope, validate_plan, validate_repo_path,
                    validate_spec)
from .store import Store, now

ACTIVE, WAITING, ESCALATED, COMPLETED = "active", "waiting_approval", "escalated", "completed"
CANCELLED, PAUSED = "cancelled", "paused"
FINISHED = (COMPLETED, CANCELLED)
# Feedback is waiting for the triage agent; the run keeps its stage until it is routed.
TRIAGE = "triage"
SYSTEM = "system"
DETAILS = ("status", "stage", "full")

# What each stage's agent needs from the run. Everything else stays out of the agent's context.
STAGE_CONTEXT: dict[str, tuple[str, ...]] = {
    "intake": ("idea", "inputs"),
    "repo_scan": ("idea", "reference_repos"),
    "scope": ("idea", "inputs", "stack", "conventions", "scope", "feature_context"),
    "spec": ("idea", "inputs", "conventions", "scope", "spec", "change_requests", "feature_context"),
    "plan": ("conventions", "commands", "spec", "plan", "feature_context", "reference_repos"),
    "build": ("conventions", "commands", "spec", "plan", "feature_context", "reference_repos", "ui_check"),
    "quality": ("commands", "checks", "security"),
    "review": ("conventions", "spec", "plan", "checks", "security", "ui_changes"),
    "pull_request": ("spec", "plan", "scope", "checks", "security", "pull_request"),
}
VERSIONED = ("spec", "plan", "ui_check", "checks", "security", "review")
DISCUSSION_KINDS = ("comment", "suggestion")
SUGGESTION_DECISIONS = ("in_progress", "approved", "rejected")
MAX_DISCUSSION_ITEMS = 500
MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
EXCERPT_CHARS = 2000
TEXT_TYPES = {".md", ".txt", ".json", ".csv", ".yaml", ".yml", ".log", ".feature"}
# Binary types are accepted only when their leading bytes match the extension.
BINARY_TYPES = {".pdf": (b"%PDF-",), ".docx": (b"PK\x03\x04",), ".xlsx": (b"PK\x03\x04",),
                ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",)}
_REQUIREMENT_KIND = {"spec": "spec", "plan": "plan", "ui_checked": "ui_check", "checks_passed": "checks",
                     "security_passed": "security", "review_passed": "review"}
GRAPH_SOURCES = ("graph", "mixed", "cache")
MAX_CONTEXT_FILES = 15
MAX_INSPECTED_FILES = 40
SEVERITY_ORDER = ("critical", "high", "medium")
SCAN_PROCEDURE = ".github/prompts/kodem-security-scan.prompt.md"
MAX_TRIAGE_ITEMS = 20
MAX_TRIAGE_DIFF_CHARS = 30_000
CONSTITUTION_PATH = ".specify/memory/constitution.md"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "feature"


def _ms_since(stamp: Any) -> int | None:
    """Milliseconds since an ISO timestamp written by store.now(); None for runs that predate it."""
    try:
        then = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return max(int((datetime.now(UTC) - then).total_seconds() * 1000), 0)


def versions(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    """Append-only versions of a stage result. Older runs stored a single dict; it becomes version 1."""
    entries = data.get(kind)
    if isinstance(entries, dict):
        legacy = dict(entries)
        if kind == "checks":
            data.setdefault("checks_failed_attempts", legacy.pop("failed_attempts", 0))
        entries = [{"id": f"{kind}-v1", "version": 1, "status": "active", "triggered_by": "initial", **legacy}] if legacy else []
        data[kind] = entries
    return entries if isinstance(entries, list) else []


def current(data: dict[str, Any], kind: str) -> dict[str, Any] | None:
    entries = versions(data, kind)
    return entries[-1] if entries and entries[-1]["status"] == "active" else None


def _same_sha(a: str | None, b: str | None) -> bool:
    """Full or abbreviated (7+ chars) commit ids of the same commit."""
    if not a or not b or min(len(a), len(b)) < 7:
        return False
    return a.lower().startswith(b.lower()) or b.lower().startswith(a.lower())


def finding_key(finding: dict[str, Any]) -> str:
    """Identity of a finding across commits: scan, CVE or rule, and package or file (not the line)."""
    where = finding.get("package") or finding.get("file") or ""
    return "|".join((finding["scan"], str(finding["id"]).strip().lower(), str(where).strip().lower()))


def check_ui_evidence(criteria: list[dict[str, Any]], evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every UI criterion is covered and every 'observed' entry says where, what was done and what was seen.
    Returns the UI criteria that could not be opened in a browser (code_read with a blocked_reason)."""
    ui_ids = [c["id"] for c in criteria if c.get("ui")]
    covered = {e["ac_id"] for e in evidence}
    missing = [i for i in ui_ids if i not in covered]
    if missing:
        raise HarnessError("Walk through every UI acceptance criterion with the Playwright MCP and record it in "
                           f"ui_evidence. Missing: {', '.join(missing)}.")
    vague = [e["ac_id"] for e in evidence
             if e["method"] == "observed" and not (e.get("url") and e.get("steps") and e.get("observed"))]
    if vague:
        raise HarnessError("observed ui_evidence needs url (the get_ui_preview link, or localhost), steps and "
                           f"observed (what the page showed). Incomplete: {', '.join(vague)}.")
    blocked = [e for e in evidence if e["method"] == "code_read" and e["ac_id"] in ui_ids]
    unexplained = [e["ac_id"] for e in blocked if not e.get("blocked_reason")]
    if unexplained:
        raise HarnessError(f"{', '.join(unexplained)}: UI criteria must be observed in the browser. If the UI "
                           "cannot be opened, set blocked_reason (the run is then escalated to a human).")
    return blocked


def ui_files(changed_files: list[dict[str, Any]], patterns: list[str]) -> list[str]:
    """Changed paths (old and new path of renames) that match a ui_checks.ui_paths pattern."""
    paths = dict.fromkeys(p for f in changed_files for p in (f.get("path"), f.get("from")) if p)
    globs = [g.lower() for g in patterns]
    return [p for p in paths if any(fnmatchcase(p.lower(), g) for g in globs)]


def _local_url(url: str) -> bool:
    parts = urlsplit(url.strip())
    return parts.scheme in ("http", "https") and parts.hostname in LOCAL_HOSTS


def _needs_ui_criteria(changed: list[str]) -> str:
    shown = ", ".join(changed[:5]) + (", ..." if len(changed) > 5 else "")
    return (f"UI files changed ({shown}) but no acceptance criterion has ui: true. Mark every criterion that a user "
            "checks in a web page with ui: true, so it is walked through in a browser.")


def _severity_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    return {s: sum(f["severity"] == s for f in findings) for s in SEVERITY_ORDER}


def _seconds(start: str, end: str) -> float:
    return round(max((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 0.0), 1)


def security_passed(data: dict[str, Any]) -> bool:
    """The latest scan passed on the very commit whose checks passed (a new commit needs a new scan)."""
    checks = current(data, "checks") or {}
    security = current(data, "security") or {}
    return bool(checks.get("passed") and security.get("passed") and _same_sha(security.get("sha"), checks.get("sha")))


class Engine:
    def __init__(self, store: Store, pipeline: Pipeline, settings: Settings, notifier: Notifier):
        self.store = store
        self.pipeline = pipeline
        self.settings = settings
        self.notifier = notifier
        # Reads a run artifact (e.g. a check patch); the API wires it to the run store.
        self.read_artifact: Callable[[str, str], str | None] | None = None

    # ------------------------------------------------------------- helpers
    def _load(self, conn, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id, conn)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        return run

    def _event(self, conn, run: dict[str, Any] | None, type: str, actor: Member | str, payload: dict | None = None,
               key: str | None = None) -> tuple[dict, bool]:
        name, kind = (actor.actor, actor.kind) if isinstance(actor, Member) else (actor, SYSTEM)
        return self.store.append_event(
            conn, type=type, actor=name, actor_kind=kind, run_id=run["id"] if run else None,
            stage=run["current_stage"] if run else None, payload=payload, idempotency_key=key,
        )

    def _deny(self, member: Member, action: str, reason: str, run_id: str | None = None) -> None:
        """Record the blocked attempt (visible in the Channel), then refuse."""
        self.store.log_event(
            type="action_blocked", run_id=run_id, actor=member.actor, actor_kind=member.kind,
            payload={"action": action, "reason": reason, "role": member.role},
        )
        raise PermissionDenied(reason)

    def _require(self, member: Member, permission: str, action: str, run_id: str | None = None) -> None:
        if not member.can(permission):
            self._deny(member, action, f"Role '{member.role}' cannot {action}.", run_id)

    def _require_stage(self, run: dict[str, Any], requirement: str) -> StageDef:
        if run["status"] != ACTIVE:
            raise HarnessError(f"Run is '{run['status']}', not active. {self._status_hint(run)}")
        stage = self.pipeline.stage(run["current_stage"])
        if requirement not in stage.requires:
            raise HarnessError(
                f"This can only be done in a stage that requires '{requirement}'. Current stage is '{stage.id}'."
            )
        return stage

    def _status_hint(self, run: dict[str, Any]) -> str:
        if run["status"] == TRIAGE:
            triage = self._open_triage(run["data"]) or {}
            speckit = self._triage_speckit(run)
            check = ("apply the " + ", ".join(f"/speckit.{c}" for c in speckit) + " rules read-only (no scripts) to "
                     "each item against the constitution, spec.md, plan.md and tasks.md, " if speckit else "")
            return (f"Feedback is being triaged ({triage.get('id', 'triage')}). Stage agents: stop and return to the "
                    f"Conductor. Triage agent: read context.triage, {check}then call route_feedback once with a level "
                    f"for every item (triage_id='{triage.get('id', '')}').")
        if run["status"] == WAITING and self.pipeline.stage(run["current_stage"]).preview:
            return ("Call wait_for_approval. Tell the user to open the build on the dashboard and try the UI preview: "
                    "approving raises the pull request, rejecting sends the build back with their comments.")
        return {
            WAITING: "Call wait_for_approval.",
            ESCALATED: "A human must resume the run from the dashboard.",
            COMPLETED: "The run is finished.",
            CANCELLED: "The owner terminated this run. Stop working on it.",
            PAUSED: "The owner paused this run. Stop working on it until they resume it from the dashboard.",
        }.get(run["status"], "")

    def _missing_requirements(self, run: dict[str, Any], stage: StageDef) -> list[str]:
        data = run["data"]
        checks = {
            "repo_profile": bool(data.get("repo_profile")),
            "spec_kit": not self._spec_kit_required() or not self._spec_kit_gaps(run),
            "scope_ready": data.get("scope", {}).get("decision") in ("proceed", "assume")
            and (data["scope"]["decision"] != "assume" or bool(data["scope"].get("assumptions"))),
            "spec": bool(current(data, "spec")),
            "plan": bool(current(data, "plan")),
            "ui_checked": not self.pipeline.ui_checks.require_local_check
            or bool((current(data, "ui_check") or {}).get("passed")),
            "checks_passed": bool((current(data, "checks") or {}).get("passed")),
            "security_passed": security_passed(data),
            "review_passed": bool((current(data, "review") or {}).get("passed")),
            "pull_request": bool(data.get("pull_request")),
        }
        return [r for r in stage.requires if not checks[r]]

    def _spec_kit_gaps(self, run: dict[str, Any]) -> list[str]:
        """What is missing for Spec-Driven Development in the scanned repo (empty list = ready)."""
        profile = run["data"].get("repo_profile")
        if not profile:
            return ["repo not scanned yet"]
        kit = profile.get("spec_kit") or {}
        gaps = []
        if not kit.get("initialized"):
            gaps.append("Spec Kit is not initialised (no .specify folder)")
        if not kit.get("constitution"):
            gaps.append(".specify/memory/constitution.md is missing or still a template")
        needed = {c for s in self.pipeline.stages for c in s.speckit}
        if self.pipeline.remediation.triage:
            needed |= set(self.pipeline.remediation.speckit)
        needed = sorted(needed - set(kit.get("commands", [])))
        if needed:
            gaps.append("missing Spec Kit commands: " + ", ".join(needed))
        return gaps

    def _spec_kit_required(self) -> bool:
        return self.pipeline.sdd is None or self.pipeline.sdd.require_spec_kit

    def _speckit_commands(self, run: dict[str, Any], commands: list[str]) -> list[str]:
        """The given Spec Kit commands. Empty when Spec Kit is optional and the repo does not have it."""
        if self._spec_kit_required():
            return commands
        kit = (run["data"].get("repo_profile") or {}).get("spec_kit") or {}
        return commands if kit.get("initialized") else []

    def _triage_speckit(self, run: dict[str, Any]) -> list[str]:
        return self._speckit_commands(run, self.pipeline.remediation.speckit)

    def _feature_dir(self, run_id: str) -> str | None:
        return self.pipeline.sdd.folder(run_id) if self.pipeline.sdd else None

    @staticmethod
    def _usage(run: dict[str, Any], stage_id: str) -> dict[str, int]:
        return run["data"].setdefault("usage", {}).setdefault(stage_id, {"calls": 0, "errors": 0, "total_calls": 0})

    def _budget(self, run: dict[str, Any]) -> tuple[str, int]:
        """Usage key and tool budget of what the run is doing now: a stage, or a triage."""
        if run["status"] == TRIAGE:
            return TRIAGE, self.pipeline.remediation.triage_tool_budget
        return run["current_stage"], self.pipeline.tool_budget(run["current_stage"])

    def _allowed_tools(self, run: dict[str, Any]) -> list[str]:
        return self.pipeline.triage_tools() if run["status"] == TRIAGE else self.pipeline.allowed_tools(
            run["current_stage"])

    def _current_agent(self, run: dict[str, Any], stage: StageDef) -> str | None:
        if run["status"] == TRIAGE:
            return "triage"
        return stage.agent

    # ------------------------------------------------------- tool policy
    def guard_tool(self, member: Member, run_id: str, tool: str) -> None:
        """Runs before every run-scoped Build Room tool call.

        Blocks tools that are not allowed in the run's current stage (logged as action_blocked)
        and meters the owner's calls against the stage budget. Over budget, the run is escalated."""
        blocked = over_budget = None
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            stage = run["current_stage"]
            key, budget = self._budget(run)
            allowed = self._allowed_tools(run)
            if tool not in allowed:
                where = "while feedback is being triaged" if run["status"] == TRIAGE else f"in stage '{stage}'"
                blocked = (f"'{tool}' is not allowed {where}. Allowed now: {', '.join(allowed)}. "
                           "Call get_run and follow next_step.")
            elif (tool not in self.pipeline.policies.unmetered_tools and run["status"] in (ACTIVE, TRIAGE)
                  and run["owner"] == member.name):
                usage = self._usage(run, key)
                if usage["calls"] >= budget:
                    over_budget = (f"Tool budget used up in {key if key == TRIAGE else f'stage {stage!r}'} "
                                   f"({budget} calls). A human must review the run and resume it.")
                else:
                    usage["calls"] += 1
                    usage["total_calls"] += 1
                    self.store.update_run(conn, run)
        if blocked:
            self._deny(member, f"call {tool}", blocked, run_id)
        if over_budget:
            self.store.log_event(type="budget_exceeded", run_id=run_id, stage=stage, actor=SYSTEM, actor_kind=SYSTEM,
                                 payload={"tool": tool, "budget": budget, **({"triage": True} if key == TRIAGE else {})})
            self.escalate(SYSTEM, run_id, over_budget)
            raise HarnessError(over_budget + " The run is escalated: stop working on it.")

    def note_tool_error(self, member: Member, run_id: str, tool: str, message: str) -> bool:
        """Count a rejected call. Returns True when the run was escalated because the same stage
        failed too many times in a row (AIDLC: stop when a failure repeats without progress)."""
        with self.store.tx() as conn:
            run = self.store.get_run(run_id, conn)
            if not run or run["status"] not in (ACTIVE, TRIAGE) or run["owner"] != member.name:
                return False
            if run["status"] == TRIAGE and tool != TRIAGE_TOOL:
                return False  # e.g. advance_stage from a stage agent still running when triage started
            stage = run["current_stage"]
            key = self._budget(run)[0]
            usage = self._usage(run, key)
            usage["errors"] += 1
            errors = usage["errors"]
            self.store.update_run(conn, run)
        limit = self.pipeline.policies.max_consecutive_errors
        if errors < limit:
            return False
        where = "while feedback was being triaged" if key == TRIAGE else f"in stage '{stage}'"
        self.escalate(SYSTEM, run_id, f"{errors} rejected calls in a row {where}. Last: {tool}: {message}")
        return True

    def note_tool_success(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        if not run or not run["data"].get("usage", {}).get(self._budget(run)[0], {}).get("errors"):
            return
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._usage(run, self._budget(run)[0])["errors"] = 0
            self.store.update_run(conn, run)
    def _append_version(self, run: dict[str, Any], kind: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Add a new version; the previous active one is kept but marked superseded."""
        data = run["data"]
        entries = versions(data, kind)
        data[kind] = entries
        new_id = f"{kind}-v{len(entries) + 1}"
        triggers = data.get("triggers", {})
        trigger = triggers.pop(kind, None) or (entries[-1]["id"] if entries else "initial")
        if not triggers:
            data.pop("triggers", None)
        for entry in entries:
            if entry["status"] == "active":
                entry.update(status="superseded", superseded_by=new_id)
        entry = {"id": new_id, "version": len(entries) + 1, "status": "active", "triggered_by": trigger, "at": now(),
                 **fields}
        entries.append(entry)
        return entry

    # ------------------------------------------------------------ queries
    def view(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        at = self.pipeline.index(run["current_stage"])
        stages = [
            {"id": s.id, "title": s.title, "agent": s.agent, "gate": s.gate, "preview": s.preview,
             "state": "done" if i < at or run["status"] == COMPLETED else "current" if i == at else "todo"}
            for i, s in enumerate(self.pipeline.stages)
        ]
        stage = self.pipeline.stage(run["current_stage"])
        return {
            "run": run,
            "stages": stages,
            "current_agent": self._current_agent(run, stage),
            "missing_requirements": self._missing_requirements(run, stage),
            "pending_approval": self.store.pending_approval(run_id),
            "approvals": self.store.approvals_for_run(run_id),
            "current": {kind: current(run["data"], kind) for kind in VERSIONED},
            "next_step": self.guidance(run),
            "policy": self._policy(run, stage),
            "limits": {"scope": self.pipeline.scope.model_dump(), "checks": self.pipeline.checks.model_dump()},
        }

    def _policy(self, run: dict[str, Any], stage: StageDef) -> dict[str, Any]:
        key, budget = self._budget(run)
        usage = run["data"].get("usage", {}).get(key, {})
        return {
            "allowed_tools": self._allowed_tools(run),
            "speckit": self._triage_speckit(run) if run["status"] == TRIAGE else self._speckit_commands(
                run, stage.speckit),
            "feature_dir": self._feature_dir(run["id"]),
            "tool_budget": budget,
            "tool_calls_used": usage.get("calls", 0),
        }

    def agent_view(self, run_id: str, detail: str = "stage") -> dict[str, Any]:
        """A small view for agents. 'status' is enough to drive the loop, 'stage' adds only the data the
        current stage needs, 'full' is the complete dashboard view."""
        if detail not in DETAILS:
            raise HarnessError(f"detail must be one of {', '.join(DETAILS)}.")
        if detail == "full":
            return self.view(run_id)
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        stage = self.pipeline.stage(run["current_stage"])
        pending = self.store.pending_approval(run_id)
        brief: dict[str, Any] = {
            "run": {k: run[k] for k in ("id", "title", "owner", "status", "current_stage", "branch", "base_branch",
                                     "repo_url")},
            "current_agent": self._current_agent(run, stage),
            "progress": f"{self.pipeline.index(stage.id) + 1}/{len(self.pipeline.stages)}",
            "missing_requirements": self._missing_requirements(run, stage),
            "pending_approval": {"id": pending["id"], "stage": pending["stage"]} if pending else None,
            "next_step": self.guidance(run),
            "policy": self._policy(run, stage),
        }
        if detail == "stage":
            brief["context"] = self._triage_context(run) if run["status"] == TRIAGE else self._stage_context(
                run, stage.id)
        return brief

    def _stage_context(self, run: dict[str, Any], stage_id: str) -> dict[str, Any]:
        data = run["data"]
        profile = data.get("repo_profile") or {}
        scope = data.get("scope") or {}
        checks = current(data, "checks")
        ui_check = current(data, "ui_check")
        available = {
            "idea": lambda: run["idea"],
            "stack": lambda: profile.get("stack"),
            "conventions": lambda: profile.get("conventions"),
            "commands": lambda: profile.get("commands"),
            "scope": lambda: {k: scope[k] for k in ("decision", "rounds_used", "open_questions", "answers",
                                                    "assumptions") if scope.get(k)} or None,
            "spec": lambda: data.get("spec"),
            "plan": lambda: data.get("plan"),
            "change_requests": lambda: [c["text"] for c in data.get("change_requests", []) if c["status"] == "open"],
            "inputs": lambda: data.get("inputs"),
            # Read-only code to learn from; changes and the pull request go to the target repo only.
            "reference_repos": lambda: [r for r in (data.get("inputs") or {}).get("repos", [])
                                        if r.get("role") == "reference"],
            "checks": lambda: {**{k: checks.get(k) for k in ("sha", "passed", "summary")},
                               "failed_attempts": data.get("checks_failed_attempts", 0),
                               **({"config_changes": checks["config_changes"]} if checks.get("config_changes") else {})}
            if checks else None,
            "security": lambda: self._security_context(data),
            "pull_request": lambda: data.get("pull_request"),
            "feature_context": lambda: {k: v for k, v in data["feature_context"].items() if k != "metrics"}
            if data.get("feature_context") else None,
            "ui_check": lambda: {"ui_paths": self.pipeline.ui_checks.ui_paths,
                                 "last": {k: ui_check.get(k) for k in ("sha", "outcome", "passed", "ui_files")}
                                 if ui_check else None},
            "ui_changes": lambda: (checks or {}).get("ui_files"),
        }
        context = {key: available[key]() for key in STAGE_CONTEXT.get(stage_id, ())}
        return {k: v for k, v in context.items() if v}

    def _security_context(self, data: dict[str, Any]) -> dict[str, Any]:
        rules = self.pipeline.security
        checks = current(data, "checks") or {}
        scan = current(data, "security")
        baseline = data.get("security_baseline")
        return {
            "scans": rules.scans, "fail_on": rules.fail_on,
            "base_sha": (data.get("repo_profile") or {}).get("base_sha"),
            "baseline": {"counts": baseline["counts"]} if baseline else None,
            "scan_commit": checks.get("sha") if checks.get("passed") else None,
            "last_scan": {k: scan.get(k) for k in ("sha", "passed", "counts", "new_counts", "blocking")} if scan else None,
            "rounds_left": max(rules.max_rounds - data.get("security_failed_rounds", 0), 0),
        }

    def _security_hint(self, run: dict[str, Any]) -> str:
        data = run["data"]
        checks = current(data, "checks") or {}
        if not checks.get("passed"):
            return f"When the checks pass, run the KODEM scans ({SCAN_PROCEDURE}) and call submit_security_scan."
        steps = []
        if not data.get("security_baseline"):
            base = (data.get("repo_profile") or {}).get("base_sha", "")
            steps.append(f"scan base commit {base[:12]} and call submit_security_scan with target='baseline'")
        steps.append(f"scan commit {checks['sha'][:12]} and call submit_security_scan with target='change'")
        return f"KODEM ({SCAN_PROCEDURE}): " + ", then ".join(steps) + "."

    def record_usage(self, run_id: str, response_chars: int) -> str | None:
        """Add a tool response's size to the stage usage (calls are metered by guard_tool); together they are
        the cost signal for agent sessions. Returns a warning when the stage tool budget is almost used up."""
        with self.store.tx() as conn:
            run = self.store.get_run(run_id, conn)
            if not run:
                return None
            key, budget = self._budget(run)
            usage = self._usage(run, key)
            usage["response_chars"] = usage.get("response_chars", 0) + response_chars
            self.store.update_run(conn, run)
        if usage["calls"] < max(1, round(budget * self.pipeline.policies.budget_warning_ratio)):
            return None
        where = "this triage" if key == TRIAGE else f"stage '{key}'"
        return (f"Budget: {usage['calls']} of {budget} Build Room calls used in {where}. "
                "Finish this stage now, or call escalate if you are stuck.")

    def guidance(self, run: dict[str, Any]) -> str:
        if run["status"] != ACTIVE:
            return self._status_hint(run)
        stage = self.pipeline.stage(run["current_stage"])
        data = run["data"]
        missing = self._missing_requirements(run, stage)
        folder = self._feature_dir(run["id"]) or f"specs/{run['id']}"
        hints = {
            "repo_profile": "Call scan_repo, then read the repo's conventions.",
            "spec_kit": ("The repo is not ready for Spec-Driven Development (" + "; ".join(self._spec_kit_gaps(run))
                         + "). A human must run 'specify init --here --ai copilot' and fill in the constitution on "
                         "the base branch. Call escalate with this reason."),
            "scope_ready": "Score the idea with the 7-point checklist and call assess_scope.",
            "spec": f"Write {folder}/spec.md and call submit_spec with its acceptance criteria.",
            "plan": f"Write {folder}/plan.md and {folder}/tasks.md, then call submit_plan with the tasks"
                    + (" and the analyze result." if self.pipeline.sdd and self.pipeline.sdd.require_analysis else "."),
            "ui_checked": f"Push branch '{run['branch']}', start the app locally and walk through every UI acceptance "
                          "criterion (ui: true) with the Playwright MCP on http://localhost:<port>, then call "
                          "submit_ui_check with the commit sha and the results. Call it even when no UI file "
                          "changed: the harness reads the diff.",
            "checks_passed": f"Commit, push branch '{run['branch']}', then call run_quality_checks with the commit sha.",
            "security_passed": self._security_hint(run) if "security_passed" in missing else "",
            "review_passed": "Review the change with the checklist. Walk through every UI acceptance criterion "
                             "(ui: true) with the Playwright MCP on the get_ui_preview link, then call submit_review.",
            "pull_request": "Open the pull request (or reuse the existing one) and call record_pull_request.",
        }
        parts = [f"Stage '{stage.id}' ({stage.title}), agent: {stage.agent or 'conductor'}."]
        speckit = self._speckit_commands(run, stage.speckit)
        if speckit:
            parts.append("Spec Kit: run " + " -> ".join(f"/speckit.{c}" for c in speckit)
                         + f" with SPECIFY_FEATURE_DIRECTORY={folder}.")
        open_changes = [c for c in data.get("change_requests", []) if c["status"] == "open"]
        if open_changes:
            parts.append("Open change requests to apply: " + " | ".join(c["text"] for c in open_changes))
        feedback = [f for f in data.get("feedback", []) if f["back_to"] == stage.id and not f.get("addressed")]
        if feedback:
            parts.append("Feedback to address (from review or approval): "
                         + " | ".join(f["comment"] or "(no comment)" for f in feedback))
        parts += [hints[m] for m in missing]
        if stage.id == "repo_scan" and data.get("repo_profile") and not data.get("feature_context"):
            parts.append("Before reading source files, call retrieve_feature_context, open only the returned line "
                         "ranges to confirm them, then call save_feature_context (search as before if the graph "
                         "is unavailable).")
        if data.get("feature_context") and "feature_context" in STAGE_CONTEXT.get(stage.id, ()):
            parts.append("context.feature_context lists the relevant files, symbols and tests confirmed at base "
                         f"{data['feature_context'].get('base_sha', '')[:7]}: start there and search only for "
                         "what it lacks.")
        if not missing:
            parts.append(f"Requirements met. Call advance_stage with from_stage='{stage.id}'.")
        return " ".join(parts)

    # ----------------------------------------------------------- lifecycle
    def start_run(self, member: Member, title: str, idea: str, repo_url: str, base_branch: str = "main",
                  client_key: str | None = None, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require(member, "start_run", "start a build")
        title, idea = title.strip(), idea.strip()
        if not (3 <= len(title) <= 120) or not (5 <= len(idea) <= 4000):
            raise HarnessError("Title must be 3-120 characters and idea 5-4000 characters.")
        with self.store.tx() as conn:
            if client_key:
                existing = conn.execute(
                    "SELECT run_id FROM events WHERE idempotency_key = ?", (f"start:{member.name}:{client_key}",)
                ).fetchone()
                if existing:
                    return self.store.get_run(existing["run_id"], conn)
            run_id = f"br-{secrets.token_hex(4)}"
            run = {
                "id": run_id, "title": title, "idea": idea, "repo_url": repo_url, "base_branch": base_branch,
                "branch": f"buildroom/{run_id}-{_slug(title)}", "owner": member.name, "status": ACTIVE,
                "current_stage": self.pipeline.stages[0].id, "data": {"stage_entered_at": now()},
            }
            if inputs:
                run["data"]["inputs"] = {**inputs, "files": []}
            self.store.insert_run(conn, run)
            self._event(conn, run, "run_started", member, {"title": title, "idea": idea, "repo_url": repo_url,
                                                           "branch": run["branch"],
                                                           **({"inputs": inputs} if inputs else {})},
                        key=f"start:{member.name}:{client_key}" if client_key else None)
            return run

    def advance(self, member: Member, run_id: str, from_stage: str, summary: str = "") -> dict[str, Any]:
        notifications: list[dict] = []
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if from_stage not in [s.id for s in self.pipeline.stages]:
                raise HarnessError(f"Unknown stage '{from_stage}'.")
            if self.pipeline.index(from_stage) < self.pipeline.index(run["current_stage"]):
                return {"already_advanced": True, "current_stage": run["current_stage"], "status": run["status"]}
            if run["status"] != ACTIVE:
                raise HarnessError(f"Run is '{run['status']}'. {self._status_hint(run)}")
            if from_stage != run["current_stage"]:
                raise HarnessError(f"Run is at '{run['current_stage']}', not '{from_stage}'.")
            stage = self.pipeline.stage(from_stage)
            missing = self._missing_requirements(run, stage)
            if missing:
                raise HarnessError(f"Cannot leave '{from_stage}' yet. Missing: {', '.join(missing)}. {self.guidance(run)}")
            for f in run["data"].get("feedback", []):
                if f["back_to"] == from_stage:
                    f["addressed"] = True
            payload: dict[str, Any] = {"summary": summary[:2000]}
            duration = _ms_since(run["data"].get("stage_entered_at"))
            if duration is not None:
                payload["duration_ms"] = duration  # time in the stage, including waits for approval or resume
            self._feature_context_metrics(run, from_stage, duration, payload)
            self._event(conn, run, "stage_completed", member, payload)
            nxt = self.pipeline.next_stage(from_stage)
            self._enter_stage(conn, run, nxt, member, notifications)
            self.store.update_run(conn, run)
        self._send(notifications)
        return {"current_stage": run["current_stage"], "status": run["status"], "next_step": self.guidance(run)}

    @staticmethod
    def _feature_context_metrics(run: dict[str, Any], from_stage: str, duration: int | None,
                                 payload: dict[str, Any]) -> None:
        """Repo Scout time with and without the graph, and how often later stages got a ready context."""
        context = run["data"].get("feature_context")
        if from_stage == "repo_scan":
            payload["feature_context_source"] = context["source"] if context else "none"
            if duration is not None:
                with_graph = bool(context) and context["source"] in GRAPH_SOURCES
                METRICS.observe_ms("repo_scan.with_graph" if with_graph else "repo_scan.without_graph", duration)
        elif "feature_context" in STAGE_CONTEXT.get(from_stage, ()):
            reuse = run["data"].setdefault("context_reuse", {"stages": 0, "with_context": 0})
            reuse["stages"] += 1
            reuse["with_context"] += int(bool(context))
            METRICS.incr("feature_context.stage_with_context" if context else "feature_context.stage_without_context")
            payload["feature_context_used"] = bool(context)

    def _enter_stage(self, conn, run: dict[str, Any], stage: StageDef, actor: Member | str, notifications: list) -> None:
        run["current_stage"] = stage.id
        usage = run["data"].get("usage", {}).get(stage.id)
        if usage:  # every visit of a stage gets a fresh budget; total_calls keeps the cost history
            usage.update(calls=0, errors=0)
        run["data"]["stage_entered_at"] = now()
        if stage.id == "done":
            run["status"] = COMPLETED
            self._event(conn, run, "run_completed", actor)
            return
        if stage.gate:
            run["status"] = WAITING
            approval_id = self.store.insert_approval(conn, run["id"], stage.id)
            self._event(conn, run, "approval_requested", actor, {"approval_id": approval_id, "gate": stage.title,
                                                                 "permission": stage.permission})
            notifications.append({"key": f"{run['id']}:approval:{approval_id}", "run_id": run["id"],
                                  "title": f"Approval needed: {stage.title}",
                                  "text": f"'{run['title']}' by {run['owner']} is waiting for {stage.title.lower()}."})
            return
        run["status"] = ACTIVE
        self._event(conn, run, "stage_started", actor, {"title": stage.title, "agent": stage.agent})

    def _send(self, notifications: list[dict]) -> None:
        for n in notifications:
            self.notifier.notify(**n)

    def approval_status(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        approvals = self.store.approvals_for_run(run_id)
        last = approvals[-1] if approvals else None
        return {"status": run["status"], "current_stage": run["current_stage"], "last_approval": last,
                "next_step": self.guidance(run)}

    def decide(self, member: Member, approval_id: int, decision: str, comment: str | None = None) -> dict[str, Any]:
        if decision not in ("approve", "reject"):
            raise HarnessError("decision must be 'approve' or 'reject'.")
        if member.kind != "human":
            self._deny(member, "approve", "Agents can never approve.")
        approval = self.store.get_approval(approval_id)
        if not approval:
            raise HarnessError(f"Unknown approval {approval_id}.")
        run = self.store.get_run(approval["run_id"])
        stage = self.pipeline.stage(approval["stage"])
        self._require(member, stage.permission, f"approve '{stage.title}'", run["id"])
        if member.name != run["owner"]:
            self._deny(member, f"approve '{stage.title}'",
                       f"Only the builder who started this build ({run['owner']}) can approve its gates.", run["id"])
        if decision == "reject" and not (comment or "").strip():
            raise HarnessError("A rejection needs a comment explaining what to change.")
        notifications: list[dict] = []
        with self.store.tx() as conn:
            approval = self.store.get_approval(approval_id, conn)
            run = self._load(conn, approval["run_id"])
            if run["status"] == PAUSED:
                raise HarnessError("The build is paused. Resume it before deciding approvals.")
            if approval["status"] != "pending":
                raise HarnessError(f"Approval {approval_id} is already {approval['status']}.")
            before = run["status"]
            triage = self._open_triage(run["data"])
            nxt = self.pipeline.next_stage(stage.id)
            if decision == "approve" and nxt.id == "done":
                if triage:
                    raise HarnessError("Approving the release finishes the build and would drop the feedback that "
                                       "is waiting for triage. Send it back instead, or approve once it has been "
                                       "routed.")
                if before == ESCALATED:
                    raise HarnessError("The build is escalated. Resume it before approving the release.")
            status = "approved" if decision == "approve" else "rejected"
            self.store.decide_approval(conn, approval_id, status, member.name, comment)
            event, _ = self._event(conn, run, f"approval_{status}", member, {"approval_id": approval_id,
                                                                             "gate": stage.title, "comment": comment,
                                                                             **({"triage": True} if status == "rejected" else {})})
            if status == "approved":
                self._enter_stage(conn, run, nxt, member, notifications)
                if before == ESCALATED:  # the decision stands; only a human resume lifts the escalation
                    run["status"] = ESCALATED
                elif triage:  # the waiting feedback is routed from the new stage
                    if triage["resume_status"] != ESCALATED:
                        triage["resume_status"] = run["status"]
                    run["status"] = TRIAGE
            else:
                self._add_triage_item(conn, run, member, "approval_rejected", event["id"], comment,
                                      self.pipeline.levels_before(stage.id),
                                      self.pipeline.remediation_level(stage.on_reject), stage.id)
            self.store.update_run(conn, run)
        self._send(notifications)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    def _invalidate_from(self, conn, run: dict[str, Any], stage_id: str, trigger: str) -> None:
        """Going back to a stage supersedes the results of that stage and every later stage,
        so they must be produced again. Nothing is deleted. The pull request is kept and updated."""
        data = run["data"]
        superseded: list[str] = []
        start = self.pipeline.index(stage_id)
        for stage in self.pipeline.stages[start:]:
            for requirement in stage.requires:
                kind = _REQUIREMENT_KIND.get(requirement)
                if not kind or not versions(data, kind):
                    continue
                for entry in versions(data, kind):
                    if entry["status"] == "active":
                        entry.update(status="superseded", superseded_by=trigger)
                        superseded.append(entry["id"])
                data.setdefault("triggers", {})[kind] = trigger
                if kind == "checks":
                    data["checks_failed_attempts"] = 0
                if kind == "security":
                    data["security_failed_rounds"] = 0
        if superseded:
            self._event(conn, run, "entries_superseded", SYSTEM, {"entries": superseded, "triggered_by": trigger})

    def request_change(self, member: Member, run_id: str, text: str) -> dict[str, Any]:
        self._require(member, "request_change", "request a change", run_id)
        text = text.strip()
        if not (5 <= len(text) <= 2000):
            raise HarnessError("Describe the change in 5-2000 characters.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            change = self._apply_change(conn, run, member, text)
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"], "change_id": change["id"]}

    def _apply_change(self, conn, run: dict[str, Any], member: Member, text: str) -> dict[str, Any]:
        """Record a change request and hand it to triage, which picks the stage it goes back to."""
        if run["status"] in FINISHED:
            raise HarnessError("The run is finished. Start a new build for further changes.")
        if run["status"] == PAUSED:
            raise HarnessError("The build is paused. Resume it before requesting changes.")
        event, _ = self._event(conn, run, "change_requested", member, {"text": text, "triage": True})
        before_spec = self.pipeline.index(run["current_stage"]) <= self.pipeline.index(self.pipeline.remediation.scope)
        levels = ["scope"] if before_spec else list(REMEDIATION_LEVELS)
        self._add_triage_item(conn, run, member, "change_requested", event["id"], text, levels, "scope",
                              "change_request")
        return {"id": event["id"]}

    # ------------------------------------------------------------ triage
    @staticmethod
    def _open_triage(data: dict[str, Any]) -> dict[str, Any] | None:
        triages = data.get("triages") or []
        return triages[-1] if triages and triages[-1]["status"] == "pending" else None

    def _add_triage_item(self, conn, run: dict[str, Any], member: Member, source: str, ref: int, text: str | None,
                         allowed: list[str], default: str, origin: str) -> None:
        """Queue feedback for the triage agent; route it at once when there is nothing to decide."""
        data = run["data"]
        triage = self._open_triage(data)
        # Escalated during an open triage: queue the item; only a human resume lifts the escalation.
        queue_only = triage is not None and run["status"] == ESCALATED
        if triage is None:
            triages = data.setdefault("triages", [])
            triage = {"id": f"tri-{len(triages) + 1}", "status": "pending", "items": [],
                      "resume_status": run["status"], "started_at": now()}
            triages.append(triage)
        elif len(triage["items"]) >= MAX_TRIAGE_ITEMS:
            raise HarnessError(f"{MAX_TRIAGE_ITEMS} pieces of feedback are already waiting for triage. "
                               "Add more once they have been routed.")
        triage["items"].append({
            "id": len(triage["items"]) + 1, "source": source, "ref": f"{source}#{ref}", "origin": origin,
            "text": mask_secrets((text or "").strip(), self.settings.secret_values())[:2000], "by": member.actor,
            "allowed_levels": allowed, "default_level": default, "at": now()})
        triage_on = self.pipeline.remediation.triage
        if not triage_on or all(len(i["allowed_levels"]) == 1 for i in triage["items"]):
            reason = "Triage is switched off: default route." if not triage_on else "Only one possible stage."
            routes = [{"item_id": i["id"], "level": i["default_level"], "reason": reason} for i in triage["items"]]
            self._apply_routes(conn, run, member, triage, routes, "harness")
            return
        if queue_only:
            return
        if run["status"] != TRIAGE:
            run["status"] = TRIAGE
            self._usage(run, TRIAGE).update(calls=0, errors=0)
            self._event(conn, run, "triage_started", SYSTEM, {"triage_id": triage["id"]})

    def _apply_routes(self, conn, run: dict[str, Any], member: Member | str, triage: dict[str, Any],
                      routes: list[dict[str, Any]], routed_by: str) -> dict[str, Any]:
        """Store every item where its level belongs and move the run back to the earliest of those stages."""
        items = {i["id"]: i for i in triage["items"]}
        if sorted(r["item_id"] for r in routes) != sorted(items):
            raise HarnessError(f"Route every item of {triage['id']} exactly once (items "
                               f"{', '.join(map(str, sorted(items)))}). Call get_run for the latest list.")
        for r in routes:
            allowed = items[r["item_id"]]["allowed_levels"]
            if r["level"] not in allowed:
                raise HarnessError(f"Item {r['item_id']} can only go to: {', '.join(allowed)}.")
        known = self.settings.secret_values()
        resolved = []
        for r in sorted(routes, key=lambda r: r["item_id"]):
            item, level = items[r["item_id"]], r["level"]
            target = self.pipeline.remediation_stage(level)
            self._send_back(run, item, level, target)
            resolved.append({"item_id": item["id"], "source": item["source"], "level": level, "back_to": target,
                             "reason": mask_secrets(" ".join(str(r.get("reason") or "").split()), known)[:300]})
        earliest = min((r["back_to"] for r in resolved), key=self.pipeline.index)
        moved_to = earliest if self.pipeline.index(earliest) < self.pipeline.index(run["current_stage"]) else None
        # Routing never lifts an escalation: the owner resumes the run, from the new stage if it moved.
        escalated = triage["resume_status"] == ESCALATED
        status = ESCALATED if escalated else ACTIVE if moved_to else triage["resume_status"]
        event, _ = self._event(conn, run, "feedback_routed", member, {
            "triage_id": triage["id"], "routes": resolved, "moved_to": moved_to, "routed_by": routed_by,
            "status": status})
        if moved_to:
            pending = self.store.pending_approval(run["id"], conn)
            if pending:
                self.store.decide_approval(conn, pending["id"], "cancelled",
                                           member.name if isinstance(member, Member) else member,
                                           "Superseded by feedback")
            self._invalidate_from(conn, run, moved_to, f"feedback_routed#{event['id']}")
            self._enter_stage(conn, run, self.pipeline.stage(moved_to), member, [])
        run["status"] = status
        triage.update(status="routed", result={"routes": resolved, "moved_to": moved_to, "routed_by": routed_by,
                                               "status": run["status"], "at": now()})
        for r in resolved:
            METRICS.incr(f"triage.routed.{r['level']}")
        duration = _ms_since(triage["started_at"])
        if routed_by == "agent" and duration is not None:
            METRICS.observe_ms("triage.duration", duration)
        return {"triage_id": triage["id"], **triage["result"], "current_stage": run["current_stage"]}

    def _send_back(self, run: dict[str, Any], item: dict[str, Any], level: str, target: str) -> None:
        """Scope changes become change requests (closed by submit_spec); the rest is feedback for its stage."""
        data = run["data"]
        if level == "scope":
            changes = data.setdefault("change_requests", [])
            changes.append({"id": len(changes) + 1, "text": item["text"], "by": item["by"], "status": "open",
                            "source": item["ref"], "at": now()})
        else:
            data.setdefault("feedback", []).append({
                "gate": item["origin"], "back_to": target, "level": level, "by": item["by"],
                "comment": item["text"] or None, "source": item["ref"], "at": now()})

    def route_feedback(self, member: Member, run_id: str, triage_id: str,
                       routes: list[dict[str, Any]]) -> dict[str, Any]:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            triage = next((t for t in run["data"].get("triages") or [] if t["id"] == triage_id), None)
            if triage is None:
                raise HarnessError(f"Unknown triage '{triage_id}'. Call get_run for the current one.")
            if triage["status"] == "routed":
                return {"already_routed": True, "triage_id": triage_id, **triage["result"],
                        "status": run["status"], "current_stage": run["current_stage"],
                        "next_step": self.guidance(run)}
            if run["status"] != TRIAGE:
                raise HarnessError(f"Run is '{run['status']}', not in triage. {self._status_hint(run)}")
            result = self._apply_routes(conn, run, member, triage, routes, "agent")
            self.store.update_run(conn, run)
        return {**result, "next_step": self.guidance(self.store.get_run(run_id))}

    def fallback_route_feedback(self, run_id: str, triage_id: str, reason: str) -> dict[str, Any] | None:
        """The harness gives every item of the open triage its default level (the triage agent took too long).
        Returns None when there is nothing to route."""
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            triage = self._open_triage(run["data"])
            if run["status"] != TRIAGE or not triage or triage["id"] != triage_id:
                return None
            resolved = [{"item_id": i["id"], "level": i["default_level"], "reason": reason} for i in triage["items"]]
            result = self._apply_routes(conn, run, SYSTEM, triage, resolved, "harness")
            self.store.update_run(conn, run)
        return result

    def _triage_context(self, run: dict[str, Any]) -> dict[str, Any]:
        data = run["data"]
        triage = self._open_triage(data) or {}
        spec, plan = current(data, "spec") or {}, current(data, "plan") or {}
        checks = current(data, "checks") or {}
        completed = self.store.find_events("checks_completed", run["id"])
        changed = (completed[-1].get("payload") or {}).get("changed_files", []) if completed and checks else []
        patch = next((r for r in checks.get("artifact_refs") or [] if r.endswith(".patch")), None)
        diff = (self.read_artifact(run["id"], patch) or "") if patch and self.read_artifact else ""
        diff = mask_secrets(diff, self.settings.secret_values())
        context = {
            "id": triage.get("id"), "stage": run["current_stage"],
            "items": [{k: i[k] for k in ("id", "source", "origin", "text", "by", "allowed_levels")}
                      for i in triage.get("items", [])],
            "levels": {lvl: self.pipeline.remediation_stage(lvl) for lvl in REMEDIATION_LEVELS},
            "spec": {"path": spec.get("path"), "acceptance_criteria": spec.get("acceptance_criteria", [])},
            "plan": {"path": plan.get("path"), "tasks_path": plan.get("tasks_path"), "tasks": plan.get("tasks", [])},
            "branch": run["branch"], "base_branch": run["base_branch"], "feature_dir": self._feature_dir(run["id"]),
            "constitution": CONSTITUTION_PATH if self._triage_speckit(run) else None,
            "checked_sha": checks.get("sha"), "changed_files": changed[:50],
            "diff": diff[:MAX_TRIAGE_DIFF_CHARS], "diff_truncated": len(diff) > MAX_TRIAGE_DIFF_CHARS,
            "pull_request": data.get("pull_request"),
        }
        return {"triage": {k: v for k, v in context.items() if v}}

    # ---------------------------------------------------------- discussion
    def _require_owner(self, member: Member, run_id: str, action: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        if member.kind != "human" or member.name != run["owner"]:
            self._deny(member, action, f"Only the build owner ({run['owner']}) can {action}.", run_id)
        return run

    def post_discussion(self, member: Member, run_id: str, kind: str, text: str) -> dict[str, Any]:
        self._require(member, "comment", "join the discussion", run_id)
        text = text.strip()
        if kind not in DISCUSSION_KINDS:
            raise HarnessError(f"kind must be one of {', '.join(DISCUSSION_KINDS)}.")
        if not (1 <= len(text) <= 2000):
            raise HarnessError("Write 1-2000 characters.")
        if kind == "suggestion":
            owner = (self.store.get_run(run_id) or {}).get("owner")
            if member.name == owner:
                self._deny(member, "suggest", "The build owner decides suggestions, so they can only comment.", run_id)
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if kind == "suggestion" and run["status"] in FINISHED:
                raise HarnessError("The run is finished. Start a new build for further changes.")
            items = run["data"].setdefault("discussion", [])
            if len(items) >= MAX_DISCUSSION_ITEMS:
                raise HarnessError("This discussion is full. Start a new build for further changes.")
            item = {"id": len(items) + 1, "kind": kind, "text": text, "by": member.name, "at": now()}
            if kind == "suggestion":
                item["status"] = "proposed"
            items.append(item)
            self._event(conn, run, "discussion_posted", member, {"item_id": item["id"], "kind": kind, "text": text})
            self.store.update_run(conn, run)
        return item

    def decide_suggestion(self, member: Member, run_id: str, item_id: int, decision: str,
                          note: str = "") -> dict[str, Any]:
        """The owner marks a suggestion in progress, approves it (the plan is rebuilt) or rejects it."""
        if decision not in SUGGESTION_DECISIONS:
            raise HarnessError(f"decision must be one of {', '.join(SUGGESTION_DECISIONS)}.")
        self._require_owner(member, run_id, "decide suggestions")
        note = note.strip()[:1000]
        if decision == "rejected" and not note:
            raise HarnessError("Say why the suggestion is rejected.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            item = next((i for i in run["data"].get("discussion", []) if i["id"] == item_id), None)
            if not item or item["kind"] != "suggestion":
                raise HarnessError(f"No suggestion #{item_id} in this build.")
            if item["status"] in ("approved", "rejected"):
                raise HarnessError(f"Suggestion #{item_id} is already {item['status']}.")
            item.update(status=decision, decided_by=member.name, decided_at=now(), note=note or None)
            self._event(conn, run, "suggestion_decided", member, {"item_id": item_id, "decision": decision,
                                                                    "text": item["text"], "note": note or None})
            if decision == "approved":
                change = self._apply_change(conn, run, member, f"Suggestion #{item_id} from {item['by']}: {item['text']}")
                item["change_id"] = change["id"]
            self.store.update_run(conn, run)
        return {"item": item, "status": run["status"], "current_stage": run["current_stage"]}

    # --------------------------------------------------------- attachments
    def add_attachment(self, member: Member, run_id: str, filename: str, content: bytes,
                       write: Any) -> dict[str, Any]:
        """Validate an upload, store it with write(stored_name, bytes) and record it in the run's inputs."""
        self._require_owner(member, run_id, "attach files")
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", filename.replace("\\", "/").rsplit("/", 1)[-1]).strip(".-")[:80]
        suffix = base[base.rfind("."):].lower() if "." in base else ""
        if suffix not in TEXT_TYPES and suffix not in BINARY_TYPES:
            allowed = ", ".join(sorted(TEXT_TYPES | BINARY_TYPES.keys()))
            raise HarnessError(f"File type '{suffix or 'none'}' is not allowed. Use one of: {allowed}.")
        if not content or len(content) > MAX_ATTACHMENT_BYTES:
            raise HarnessError(f"Files must be 1 byte to {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
        excerpt = None
        if suffix in TEXT_TYPES:
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                raise HarnessError(f"'{base}' is not UTF-8 text.") from None
            text = mask_secrets(text, self.settings.secret_values())
            content = text.encode("utf-8")
            excerpt = text[:EXCERPT_CHARS]
        elif not content.startswith(BINARY_TYPES[suffix]):
            raise HarnessError(f"'{base}' does not look like a {suffix} file.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] in FINISHED:
                raise HarnessError("The run is finished.")
            inputs = run["data"].setdefault("inputs", {"repos": [], "jira": [], "links": [], "files": []})
            files = inputs.setdefault("files", [])
            if len(files) >= MAX_ATTACHMENTS:
                raise HarnessError(f"A build can have at most {MAX_ATTACHMENTS} files.")
            stored = f"{len(files) + 1:02d}-{base}"
            write(stored, content)
            meta = {"name": stored, "original": filename[:200], "size": len(content), "type": suffix.lstrip("."),
                    "by": member.name, "at": now()}
            files.append({**meta, **({"excerpt": excerpt} if excerpt else {})})
            self._event(conn, run, "attachment_added", member, meta)
            self.store.update_run(conn, run)
        return meta

    def escalate(self, actor: Member | str, run_id: str, reason: str) -> bool:
        """Returns False when the run was already escalated, paused or finished (nothing changed)."""
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] in (ESCALATED, PAUSED, *FINISHED):
                return False
            run["status"] = ESCALATED
            self._event(conn, run, "run_escalated", actor, {"reason": reason[:2000]})
            self.store.update_run(conn, run)
        self.notifier.notify(key=f"{run_id}:escalated:{secrets.token_hex(3)}", run_id=run_id,
                             title="Build needs help", text=f"'{run['title']}' stopped: {reason[:300]}")
        return True

    def resume(self, member: Member, run_id: str, note: str = "") -> dict[str, Any]:
        self._require(member, "resume_run", "resume a build", run_id)
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] != ESCALATED:
                raise HarnessError("Only escalated runs can be resumed.")
            # Decisions taken while escalated (e.g. an approved gate) may have moved the run on.
            baseline = WAITING if self.store.pending_approval(run_id, conn) else ACTIVE
            triage = self._open_triage(run["data"])
            if triage:
                triage["resume_status"] = baseline
            run["status"] = TRIAGE if triage else baseline
            usage = run["data"].get("usage", {}).get(self._budget(run)[0])
            if usage:  # a human resumed the run: new budget and error allowance for this stage
                usage.update(calls=0, errors=0)
            run["data"]["checks_failed_attempts"] = 0
            run["data"]["security_failed_rounds"] = 0
            run["data"]["review_send_backs"] = 0
            self._event(conn, run, "run_resumed", member, {"note": note[:1000], "status": run["status"]})
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    def pause(self, member: Member, run_id: str) -> dict[str, Any]:
        """The owner pauses a build: no agent or watcher works on it until the owner resumes it."""
        self._require_owner(member, run_id, "pause the build")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] not in (ACTIVE, WAITING, TRIAGE):
                raise HarnessError(f"Only a build in progress can be paused; this one is {run['status']}.")
            run["data"]["paused_from"] = run["status"]
            run["status"] = PAUSED
            self._event(conn, run, "run_paused", member, {})
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    def unpause(self, member: Member, run_id: str, note: str = "") -> dict[str, Any]:
        self._require_owner(member, run_id, "resume the build")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] != PAUSED:
                raise HarnessError("Only a paused build can be resumed this way.")
            run["status"] = run["data"].pop("paused_from", ACTIVE)
            self._event(conn, run, "run_unpaused", member, {"note": note.strip()[:1000], "status": run["status"]})
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    def cancel(self, member: Member, run_id: str, reason: str = "") -> dict[str, Any]:
        """The owner terminates a build. This is final: no agent or watcher picks it up again."""
        self._require_owner(member, run_id, "terminate the build")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] in FINISHED:
                raise HarnessError(f"The run is already {run['status']}.")
            pending = self.store.pending_approval(run_id, conn)
            if pending:
                self.store.decide_approval(conn, pending["id"], "cancelled", member.name, "Build terminated")
            triage = self._open_triage(run["data"])
            if triage:
                triage.update(status="cancelled", cancelled_at=now())
            run["data"].pop("paused_from", None)
            run["status"] = CANCELLED
            self._event(conn, run, "run_cancelled", member, {"reason": reason.strip()[:1000]})
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    # ------------------------------------------------------- stage results
    def scan_context(self, run_id: str) -> dict[str, Any]:
        """The run, checked to be in the repo scan (before the repo is cloned)."""
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        self._require_stage(run, "repo_profile")
        return run

    def save_repo_profile(self, member: Member, run_id: str, profile: dict[str, Any], sha: str) -> None:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "repo_profile")
            run["data"]["repo_profile"] = {**profile, "base_sha": sha}
            self._event(conn, run, "repo_scanned", member, {"stack": profile["stack"], "commands": profile["commands"],
                                                            "base_sha": sha})
            self.store.update_run(conn, run)

    def save_conventions(self, member: Member, run_id: str, summary: str) -> None:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "repo_profile")
            if not run["data"].get("repo_profile"):
                raise HarnessError("Call scan_repo first.")
            run["data"]["repo_profile"]["conventions"] = summary[:4000]
            self._event(conn, run, "conventions_recorded", member, {"summary": summary[:4000]})
            self.store.update_run(conn, run)

    # ----------------------------------------------------- feature context
    def feature_context_run(self, run_id: str) -> dict[str, Any]:
        """The run, checked to be in the repo scan after scan_repo (the graph needs the checked-out base commit)."""
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        self._require_stage(run, "repo_profile")
        if not (run["data"].get("repo_profile") or {}).get("base_sha"):
            raise HarnessError("Call scan_repo first.")
        return run

    def record_feature_candidate(self, member: Member, run_id: str, context: dict[str, Any] | None,
                                 graph: dict[str, Any]) -> None:
        """Keep the graph's verified answer until the Repo Scout confirms it with save_feature_context."""
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "repo_profile")
            base_sha = run["data"]["repo_profile"]["base_sha"]
            if graph["status"] != "reused":  # a repeated call keeps the original answer and its graph status
                run["data"]["feature_context_candidate"] = {"base_sha": base_sha, "graph": graph,
                                                             **({"context": context} if context else {})}
            payload = {k: graph[k] for k in ("status", "reason", "latency_ms", "files_discovered", "files_verified",
                                             "symbols_discovered", "symbols_verified", "reused_from") if k in graph}
            self._event(conn, run, "feature_context_retrieved", member, payload)
            self.store.update_run(conn, run)
        METRICS.incr(f"graph.status.{graph['status']}")
        METRICS.incr("feature_context.files_discovered", int(graph.get("files_discovered", 0)))

    def save_feature_context(self, member: Member, run_id: str, relevant: list[dict[str, str]], inspected: list[str],
                             notes: str = "") -> dict[str, Any]:
        """The confirmed context later stages reuse. Graph entries keep their symbols, tests and links; files the
        Repo Scout found by search are added as they are. Paths must already exist (checked by the caller)."""
        if not 1 <= len(relevant) <= MAX_CONTEXT_FILES:
            raise HarnessError(f"List 1-{MAX_CONTEXT_FILES} relevant files.")
        if len(inspected) > MAX_INSPECTED_FILES:
            raise HarnessError(f"List at most {MAX_INSPECTED_FILES} inspected files.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "repo_profile")
            data = run["data"]
            base_sha = (data.get("repo_profile") or {}).get("base_sha")
            if not base_sha:
                raise HarnessError("Call scan_repo first.")
            candidate = data.get("feature_context_candidate") or {}
            graph = candidate.get("graph", {}) if candidate.get("base_sha") == base_sha else {}
            found = candidate.get("context", {}) if graph else {}
            by_file = {f["file"]: f for f in found.get("files", [])}
            files: list[dict[str, Any]] = []
            for item in relevant:
                path = validate_repo_path(item["path"]).removeprefix("./")
                if any(f["file"] == path for f in files):
                    continue
                why = [w for w in [item.get("why", "").strip()[:200]] if w]
                if path in by_file:
                    entry = {**by_file[path], "source": "graph"}
                    entry["why"] = (why + entry.get("why", []))[:2]
                else:
                    entry = {"file": path, "source": "search", "why": why}
                files.append({k: v for k, v in entry.items() if v})
            keep = {f["file"] for f in files}
            sources = {f["source"] for f in files}
            source = "mixed" if len(sources) > 1 else sources.pop()
            if source == "graph" and graph.get("status") == "cache":
                source = "cache"
            inspected_files = sorted({validate_repo_path(p).removeprefix("./") for p in inspected})
            context: dict[str, Any] = {
                "base_sha": base_sha, "source": source, "files": files,
                "tests": [t for t in found.get("tests", []) if t["file"] in keep],
                "endpoints": [e for e in found.get("endpoints", []) if e["file"] in keep],
                "links": [link for link in found.get("links", []) if link["file"] in keep],
                "notes": notes.strip()[:1500],
            }
            context = {k: v for k, v in context.items() if v}
            context["metrics"] = {
                "graph_status": graph.get("status", "not_used"),
                "graph_latency_ms": graph.get("latency_ms", 0),
                "files_discovered": graph.get("files_discovered", 0),
                "files_verified": graph.get("files_verified", 0),
                "files_inspected": len(inspected_files),
                "files_relevant": len(files),
                "time_to_context_ms": _ms_since(data.get("stage_entered_at")),
            }
            data["feature_context"] = context
            self._event(conn, run, "feature_context_recorded", member,
                        {"source": source, "files": sorted(keep), "inspected": inspected_files[:MAX_INSPECTED_FILES],
                         **context["metrics"]})
            self.store.update_run(conn, run)
        METRICS.incr("feature_context.files_inspected", len(inspected_files))
        METRICS.incr("feature_context.files_relevant", len(files))
        if context["metrics"]["time_to_context_ms"] is not None:
            METRICS.observe_ms(f"repo_scan.time_to_context.{'graph' if source in GRAPH_SOURCES else 'search'}",
                               context["metrics"]["time_to_context_ms"])
        return context

    def assess(self, member: Member, run_id: str, checklist: dict[str, bool], questions: list[Question]) -> dict[str, Any]:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "scope_ready")
            scope = run["data"].setdefault("scope", {"rounds_used": 0, "answers": [], "assumptions": []})
            result = assess_scope(checklist, questions, scope["rounds_used"], self.pipeline.scope)
            scope["rounds_used"] = result.round
            scope["decision"] = result.decision
            scope["checklist"] = checklist
            if result.questions:
                scope["open_questions"] = [q.model_dump() for q in result.questions]
            self._event(conn, run, "scope_assessed", member, result.model_dump())
            self.store.update_run(conn, run)
            return result.model_dump()

    def record_clarifications(self, member: Member, run_id: str, answers: list[dict[str, str]],
                              assumptions: list[str]) -> dict[str, Any]:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "scope_ready")
            scope = run["data"].setdefault("scope", {"rounds_used": 0, "answers": [], "assumptions": []})
            scope["answers"] += [{"question_id": a.get("question_id", ""), "answer": a.get("answer", "")[:1000]}
                                 for a in answers]
            scope["assumptions"] += [a[:500] for a in assumptions if a.strip()]
            scope.pop("open_questions", None)
            self._event(conn, run, "clarifications_recorded", member, {"answers": answers, "assumptions": assumptions})
            self.store.update_run(conn, run)
            return {"rounds_used": scope["rounds_used"], "next_step": self.guidance(run)}

    def submit_spec(self, member: Member, run_id: str, spec_path: str, criteria: list[AcceptanceCriterion],
                    open_clarifications: int = 0) -> dict:
        path = validate_repo_path(spec_path)
        validate_spec(criteria, self.pipeline.scope)
        sdd = self.pipeline.sdd
        if sdd:
            self._expect_path(path, run_id, "spec.md")
            if open_clarifications > sdd.max_open_clarifications:
                raise HarnessError(
                    f"The spec still has {open_clarifications} [NEEDS CLARIFICATION] markers "
                    f"(max {sdd.max_open_clarifications}). Resolve them with /speckit.clarify, then submit again.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "spec")
            spec = self._append_version(run, "spec", {"path": path,
                                                      "acceptance_criteria": [c.model_dump() for c in criteria],
                                                      "open_clarifications": open_clarifications})
            for change in run["data"].get("change_requests", []):
                if change["status"] == "open":
                    change["status"] = "applied"
            self._event(conn, run, "spec_submitted", member, spec)
            self.store.update_run(conn, run)
            return {"next_step": self.guidance(run)}

    def _expect_path(self, path: str, run_id: str, filename: str) -> None:
        expected = f"{self.pipeline.sdd.folder(run_id)}/{filename}"
        if path != expected:
            raise HarnessError(f"Spec Kit files of this run live in its feature folder: use '{expected}', not '{path}'.")

    def submit_plan(self, member: Member, run_id: str, plan_path: str, tasks: list[Task],
                    tasks_path: str | None = None, analysis: Analysis | None = None) -> dict:
        path = validate_repo_path(plan_path)
        tasks_file = validate_repo_path(tasks_path) if tasks_path else None
        sdd = self.pipeline.sdd
        if sdd:
            self._expect_path(path, run_id, "plan.md")
            if not tasks_file:
                raise HarnessError("Run /speckit.tasks and pass tasks_path (the tasks.md file).")
            self._expect_path(tasks_file, run_id, "tasks.md")
            if sdd.require_analysis:
                if analysis is None:
                    raise HarnessError("Run /speckit.analyze and pass its result as analysis.")
                if not analysis.constitution_ok or analysis.critical > sdd.max_critical_findings:
                    raise HarnessError(
                        f"/speckit.analyze found {analysis.critical} CRITICAL issue(s)"
                        + (" including constitution conflicts" if not analysis.constitution_ok else "")
                        + ". Fix spec, plan or tasks, run /speckit.analyze again, then submit.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "plan")
            spec = current(run["data"], "spec")
            if not spec:
                raise HarnessError("No spec yet. The spec must be submitted before the plan.")
            validate_plan(tasks, [c["id"] for c in spec["acceptance_criteria"]], self.pipeline.scope)
            fields: dict[str, Any] = {"path": path, "tasks": [t.model_dump() for t in tasks]}
            if tasks_file:
                fields["tasks_path"] = tasks_file
            if analysis:
                fields["analysis"] = analysis.model_dump()
            plan = self._append_version(run, "plan", fields)
            self._event(conn, run, "plan_submitted", member, plan)
            self.store.update_run(conn, run)
            return {"next_step": self.guidance(run)}

    def checks_context(self, run_id: str, requirement: str = "checks_passed") -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        self._require_stage(run, requirement)
        if not run["data"].get("repo_profile"):
            raise HarnessError("No repo profile. The repo scan must run first.")
        return run

    def record_check_event(self, member: Member, run_id: str, type: str, payload: dict[str, Any]) -> None:
        """Live progress of a check attempt (checks_started, check_step); the outcome is recorded by record_checks."""
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] != ACTIVE:  # paused or terminated while the checks were running
                return
            self._event(conn, run, type, member, payload)

    def record_checks(self, member: Member, run_id: str, sha: str, outcome: dict[str, Any]) -> dict[str, Any]:
        escalate_reason = None
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "checks_passed")
            data = run["data"]
            failed_attempts = data.get("checks_failed_attempts", 0) + (0 if outcome["passed"] else 1)
            compact = compact_event(outcome)
            tests = compact["tests"] or {}
            entry = self._append_version(run, "checks", {
                "attempt": outcome.get("attempt") or len(versions(data, "checks")) + 1,
                "sha": sha, "passed": outcome["passed"], "summary": outcome["summary"],
                "failed_attempts": failed_attempts,
                "tests": {k: tests.get(k) for k in ("source", "passed", "failed", "skipped", "total")},
                "config_changes": compact["config_changes"],
                "ui_files": ui_files(compact["changed_files"], self.pipeline.ui_checks.ui_paths)[:50],
                "artifact_refs": compact["artifact_refs"],
            })
            data["checks_failed_attempts"] = failed_attempts
            attempts_left = max(self.pipeline.checks.max_retries - failed_attempts, 0)
            self._event(conn, run, "checks_completed", member, {**entry, **compact})
            if not outcome["passed"] and failed_attempts > self.pipeline.checks.max_retries:
                escalate_reason = f"Checks still failing after {self.pipeline.checks.max_retries} fix attempts: {outcome['summary']}"
            self.store.update_run(conn, run)
        if escalate_reason:
            self.escalate(SYSTEM, run_id, escalate_reason)
        return {
            "passed": outcome["passed"],
            "attempt": entry["attempt"],
            "summary": outcome["summary"],
            "results": compact_results(outcome["results"], self.pipeline.policies.max_output_chars),
            **({"config_changes": compact["config_changes"]} if compact["config_changes"] else {}),
            "fix_attempts_left": attempts_left,
            "escalated": bool(escalate_reason),
            "next_step": "Stop. A human must help; the run is escalated." if escalate_reason else self.guidance(
                self.store.get_run(run_id)),
        }

    def _security_timing(self, run_id: str, at: str) -> dict[str, Any]:
        """Wall-clock split of the round that this change scan ends, taken from the run's events.
        fix round: last failed scan -> fix pushed (first checks_started) -> checks pass -> this scan.
        first round: last passing checks (or the baseline, if later) -> this scan."""
        found = {t: self.store.find_events(t, run_id) for t in (
            "security_passed", "security_failed", "security_baseline_recorded", "checks_started", "checks_completed")}

        def pick(types: tuple[str, ...], after: int, newest: bool) -> dict[str, Any] | None:
            events = [e for t in types for e in found[t] if e["id"] > after]
            return (max if newest else min)(events, key=lambda e: e["id"]) if events else None

        previous = pick(("security_passed", "security_failed"), 0, newest=True)
        if previous and previous["type"] == "security_failed":
            start = previous["created_at"]
            pushed = pick(("checks_started",), previous["id"], newest=False)
            checked = pick(("checks_completed",), previous["id"], newest=True)
            timing: dict[str, Any] = {
                "round": "fix", "total_s": _seconds(start, at),
                "check_attempts": sum(e["id"] > previous["id"] for e in found["checks_completed"])}
            if pushed:
                timing["fix_s"] = _seconds(start, pushed["created_at"])
            if pushed and checked:
                timing["checks_s"] = _seconds(pushed["created_at"], checked["created_at"])
            if checked:
                timing["rescan_s"] = _seconds(checked["created_at"], at)
            return timing
        anchor = pick(("checks_completed", "security_baseline_recorded"), 0, newest=True)
        return {"round": "first", **({"scan_s": _seconds(anchor["created_at"], at)} if anchor else {})}

    def submit_security_scan(self, member: Member, run_id: str, target: str, sha: str, scans: list[dict[str, Any]],
                             findings: list[dict[str, Any]], artifact_ref: str | None = None) -> dict[str, Any]:
        """Record a KODEM scan. 'baseline' scans the base commit once per run; 'change' scans the commit whose
        checks passed and fails on findings at fail_on severities that the baseline does not have."""
        rules = self.pipeline.security
        reported = {s["type"]: s for s in scans}
        missing = [t for t in rules.scans if t not in reported]
        if missing:
            raise HarnessError(f"Report every configured KODEM scan. Missing: {', '.join(missing)}.")
        if any(f["scan"] not in reported for f in findings):
            raise HarnessError("Every finding must belong to a reported scan.")
        broken = [s for t, s in reported.items() if t in rules.scans and s["status"] != "completed"]
        durations = {t: s["duration_s"] for t, s in reported.items() if s.get("duration_s") is not None}
        escalate_reason = None
        result: dict[str, Any] = {}
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "security_passed")
            data = run["data"]
            if broken:
                escalate_reason = "KODEM scan could not run (a human must fix the scanner setup): " + "; ".join(
                    f"{s['type']}: {s.get('error') or 'failed'}" for s in broken)
                result = {"passed": False}
            elif target == "baseline":
                base = (data.get("repo_profile") or {}).get("base_sha")
                if not _same_sha(sha, base):
                    raise HarnessError(f"The baseline must scan the base commit {str(base)[:12]}, not {sha[:12]}.")
                counts = _severity_counts(findings)
                data["security_baseline"] = {"sha": base, "keys": sorted({finding_key(f) for f in findings}),
                                             "counts": counts, "scan_durations": durations,
                                             "artifact_ref": artifact_ref, "at": now()}
                self._event(conn, run, "security_baseline_recorded", member,
                            {"sha": base, "counts": counts, "scan_durations": durations, "artifact_ref": artifact_ref})
                result = {"baseline_recorded": True, "counts": counts}
            else:
                baseline = data.get("security_baseline")
                if not baseline:
                    raise HarnessError("Scan the base commit first and submit it with target='baseline'.")
                checks = current(data, "checks")
                if not checks or not checks.get("passed"):
                    raise HarnessError("Run the quality checks until they pass, then scan that commit.")
                if not _same_sha(sha, checks["sha"]):
                    raise HarnessError(f"Scan the commit the checks passed on ({checks['sha'][:12]}), not {sha[:12]}.")
                known = set(baseline["keys"])
                new = [f for f in findings if finding_key(f) not in known]
                blocking = [f for f in new if f["severity"] in rules.fail_on]
                passed = not blocking
                rounds = data.get("security_failed_rounds", 0) + (0 if passed else 1)
                data["security_failed_rounds"] = rounds
                timing = self._security_timing(run_id, now())
                if timing["round"] == "fix":
                    METRICS.observe_ms("security.fix_round", timing["total_s"] * 1000)
                entry = self._append_version(run, "security", {
                    "sha": checks["sha"], "passed": passed, "counts": _severity_counts(findings),
                    "new_counts": _severity_counts(new), "blocking": blocking[:50], "findings": findings[:200],
                    "failed_rounds": rounds, "scan_durations": durations, "timing": timing,
                    "artifact_refs": [artifact_ref] if artifact_ref else [],
                })
                self._event(conn, run, "security_passed" if passed else "security_failed", member,
                            {k: v for k, v in entry.items() if k != "findings"})
                if not passed and rounds > rules.max_rounds:
                    escalate_reason = (f"New {'/'.join(rules.fail_on)} KODEM findings remain after "
                                       f"{rules.max_rounds} fix rounds.")
                result = {"passed": passed, "counts": entry["counts"], "new_counts": entry["new_counts"],
                          "blocking": blocking[:20], "rounds_left": max(rules.max_rounds - rounds, 0), "timing": timing}
            self.store.update_run(conn, run)
        for scan_type, seconds in durations.items():
            METRICS.observe_ms(f"security.scan.{scan_type}", seconds * 1000)
        if escalate_reason:
            self.escalate(SYSTEM, run_id, escalate_reason)
            return {**result, "escalated": True, "next_step": "Stop. A human must help; the run is escalated."}
        return {**result, "escalated": False, "next_step": self.guidance(self.store.get_run(run_id))}

    def record_ui_check(self, member: Member, run_id: str, sha: str, changed_files: list[dict[str, Any]],
                        results: list[dict[str, Any]]) -> dict[str, Any]:
        """The Builder's Playwright walk-through on a local server, judged against the UI files the pushed commit
        changed (ui_checks.ui_paths). No UI change passes; a UI change needs every ui: true criterion observed."""
        results = [{**e, "source": "local"} if e.get("url") else e for e in results[:20]]
        remote = sorted({e["ac_id"] for e in results if e.get("url") and not _local_url(e["url"])})
        if remote:
            raise HarnessError(f"{', '.join(remote)}: the local UI check runs on the app started on your machine. "
                               "Use http://localhost:<port>/... urls.")
        escalate_reason = None
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "ui_checked")
            spec = current(run["data"], "spec")
            criteria = spec["acceptance_criteria"] if spec else []
            unknown = sorted({e["ac_id"] for e in results} - {c["id"] for c in criteria})
            if unknown:
                raise HarnessError(f"results name unknown acceptance criteria: {unknown}. Use ids from the spec.")
            changed = ui_files(changed_files, self.pipeline.ui_checks.ui_paths)
            blocked: list[dict[str, Any]] = []
            if not changed:
                outcome = "no_ui_change"
            elif not any(c.get("ui") for c in criteria):
                outcome = "needs_ui_criteria"
            else:
                blocked = check_ui_evidence(criteria, results)
                # A failure is fixed in the build; only a check that would pass needs the blocked UI escalated.
                outcome = ("failed" if any(e["result"] == "fail" for e in results)
                           else "blocked" if blocked else "passed")
            entry = self._append_version(run, "ui_check", {
                "sha": sha, "outcome": outcome, "passed": outcome in ("no_ui_change", "passed"),
                "ui_files": changed[:50], "results": results})
            event, _ = self._event(conn, run, "ui_check_recorded", member, entry)
            if outcome == "needs_ui_criteria":
                self._add_triage_item(conn, run, member, "ui_check", event["id"], _needs_ui_criteria(changed),
                                      ["scope"], "scope", "build")
            elif outcome == "blocked":
                escalate_reason = "UI acceptance criteria could not be opened in a local browser: " + "; ".join(
                    f"{e['ac_id']}: {e['blocked_reason']}" for e in blocked)
            self.store.update_run(conn, run)
        if escalate_reason:
            self.escalate(SYSTEM, run_id, escalate_reason)
        run = self.store.get_run(run_id)
        next_step = {
            "failed": "Fix the failing UI criteria with a test first, push, walk through them again on the local "
                      "server and call submit_ui_check with the new commit.",
            "blocked": "Stop. A human must make the app start locally and resume the run; then check the UI "
                       "criteria again.",
        }.get(outcome) or self.guidance(run)
        return {"passed": entry["passed"], "outcome": outcome, "ui_files": changed[:20],
                "escalated": bool(escalate_reason), "current_stage": run["current_stage"], "status": run["status"],
                "next_step": next_step}

    def submit_review(self, member: Member, run_id: str, checklist: dict[str, bool], findings: list[str],
                      ui_evidence: list[dict[str, str]] | None = None) -> dict:
        required = ("acceptance_criteria_tested", "conventions_followed", "security_ok", "no_secrets")
        missing = [k for k in required if k not in checklist]
        if missing:
            raise HarnessError(f"Review checklist must include: {', '.join(missing)}.")
        ui_evidence = (ui_evidence or [])[:20]
        findings = list(findings) + [
            f"{e['ac_id']}: UI check failed ({e['method']}){': ' + e['note'] if e.get('note') else ''}"
            for e in ui_evidence if e["result"] == "fail"] + [
            f"{e['ac_id']}: browser console errors: {'; '.join(e['console_errors'][:3])}"
            for e in ui_evidence if e.get("console_errors")]
        reviewed_ok = all(checklist[k] for k in required) and all(e["result"] == "pass" for e in ui_evidence)
        escalate_reason = None
        ui_blocked = False
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "review_passed")
            spec = current(run["data"], "spec")
            criteria = spec["acceptance_criteria"] if spec else []
            known = {c["id"] for c in criteria}
            unknown = sorted({e["ac_id"] for e in ui_evidence} - known)
            if unknown:
                raise HarnessError(f"ui_evidence names unknown acceptance criteria: {unknown}. Use ids from the spec.")
            changed_ui = (current(run["data"], "checks") or {}).get("ui_files") or []
            ui_rule = None
            if self.pipeline.ui_checks.require_observed and changed_ui and not any(c.get("ui") for c in criteria):
                ui_rule = _needs_ui_criteria(changed_ui)
                findings.append(ui_rule)
            passed = reviewed_ok and not ui_rule
            blocked = check_ui_evidence(criteria, ui_evidence) if self.pipeline.ui_checks.require_observed else []
            # A failed review goes to triage anyway; only a review that would pass needs the blocked UI checked.
            if passed and blocked:
                ui_blocked = True
                escalate_reason = "UI acceptance criteria could not be opened in a browser: " + "; ".join(
                    f"{e['ac_id']}: {e['blocked_reason']}" for e in blocked)
            else:
                review = self._append_version(run, "review", {"passed": passed, "checklist": checklist,
                                                              "findings": findings[:50], "ui_evidence": ui_evidence,
                                                              "ui_files": changed_ui})
                event, _ = self._event(conn, run, "review_passed" if passed else "review_failed", member,
                                       review if passed else {**review, "triage": True})
                if not passed:
                    sent = run["data"]["review_send_backs"] = run["data"].get("review_send_backs", 0) + 1
                    if not reviewed_ok:
                        self._add_triage_item(conn, run, member, "review_failed", event["id"],
                                              "; ".join(f for f in findings if f != ui_rule),
                                              list(REMEDIATION_LEVELS), "code", "review")
                    if ui_rule:
                        self._add_triage_item(conn, run, member, "review_failed", event["id"], ui_rule, ["scope"],
                                              "scope", "review")
                    limit = self.pipeline.remediation.max_review_send_backs
                    if sent > limit:
                        escalate_reason = (f"The AI review failed {sent} times (limit {limit}). A human must check "
                                           "the findings; resuming hands them to triage.")
                self.store.update_run(conn, run)
        if escalate_reason:
            self.escalate(SYSTEM, run_id, escalate_reason)
        run = self.store.get_run(run_id)
        next_step = ("Stop. A human must make the UI reachable (preview build or local start) and resume the run; "
                     "then check the UI criteria again." if ui_blocked else self.guidance(run))
        return {"passed": passed and not ui_blocked, "escalated": bool(escalate_reason),
                "current_stage": run["current_stage"], "status": run["status"], "next_step": next_step}

    def record_pull_request(self, member: Member, run_id: str, url: str, number: int) -> dict[str, Any]:
        if not re.match(r"^https://[^\s]+/pull/\d+$", url):
            raise HarnessError("url must be the pull request URL, e.g. https://github.com/org/repo/pull/12.")
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            existing = run["data"].get("pull_request")
            if existing:
                if existing["url"] != url:
                    raise HarnessError(f"This run already has pull request {existing['url']}. Update that one.")
                return {"already_recorded": True, "pull_request": existing}
            self._require_stage(run, "pull_request")
            run["data"]["pull_request"] = {"url": url, "number": number}
            self._event(conn, run, "pull_request_recorded", member, run["data"]["pull_request"])
            self.store.update_run(conn, run)
            return {"pull_request": run["data"]["pull_request"], "next_step": self.guidance(run)}

    def note(self, member: Member, run_id: str, message: str) -> None:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] == CANCELLED:
                raise HarnessError(self._status_hint(run))
            self._event(conn, run, "agent_note", member, {"message": message[:2000]})
