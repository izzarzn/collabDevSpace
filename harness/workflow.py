"""The workflow engine: enforces the pipeline, gates, roles, retry limits and recovery."""

from __future__ import annotations

import re
import secrets
from typing import Any

from .config import Settings
from .notify import Notifier
from .pipeline import Pipeline, StageDef
from .policy import HarnessError, Member, PermissionDenied
from .scope import AcceptanceCriterion, Question, Task, assess_scope, validate_plan, validate_repo_path, validate_spec
from .store import Store, now

ACTIVE, WAITING, ESCALATED, COMPLETED = "active", "waiting_approval", "escalated", "completed"
SYSTEM = "system"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "feature"


class Engine:
    def __init__(self, store: Store, pipeline: Pipeline, settings: Settings, notifier: Notifier):
        self.store = store
        self.pipeline = pipeline
        self.settings = settings
        self.notifier = notifier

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
        return {
            WAITING: "Call wait_for_approval.",
            ESCALATED: "A human must resume the run from the dashboard.",
            COMPLETED: "The run is finished.",
        }.get(run["status"], "")

    def _missing_requirements(self, run: dict[str, Any], stage: StageDef) -> list[str]:
        data = run["data"]
        checks = {
            "repo_profile": bool(data.get("repo_profile")),
            "scope_ready": data.get("scope", {}).get("decision") in ("proceed", "assume")
            and (data["scope"]["decision"] != "assume" or bool(data["scope"].get("assumptions"))),
            "spec": bool(data.get("spec")),
            "plan": bool(data.get("plan")),
            "checks_passed": bool(data.get("checks", {}).get("passed")),
            "review_passed": bool(data.get("review", {}).get("passed")),
            "pull_request": bool(data.get("pull_request")),
        }
        return [r for r in stage.requires if not checks[r]]

    # ------------------------------------------------------------ queries
    def view(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        current = self.pipeline.index(run["current_stage"])
        stages = [
            {"id": s.id, "title": s.title, "agent": s.agent, "gate": s.gate,
             "state": "done" if i < current or run["status"] == COMPLETED else "current" if i == current else "todo"}
            for i, s in enumerate(self.pipeline.stages)
        ]
        stage = self.pipeline.stage(run["current_stage"])
        return {
            "run": run,
            "stages": stages,
            "current_agent": stage.agent,
            "missing_requirements": self._missing_requirements(run, stage),
            "pending_approval": self.store.pending_approval(run_id),
            "approvals": self.store.approvals_for_run(run_id),
            "next_step": self.guidance(run),
            "limits": {"scope": self.pipeline.scope.model_dump(), "checks": self.pipeline.checks.model_dump()},
        }

    def guidance(self, run: dict[str, Any]) -> str:
        if run["status"] != ACTIVE:
            return self._status_hint(run)
        stage = self.pipeline.stage(run["current_stage"])
        data = run["data"]
        missing = self._missing_requirements(run, stage)
        hints = {
            "repo_profile": "Call scan_repo, then read the repo's conventions.",
            "scope_ready": "Score the idea with the 7-point checklist and call assess_scope.",
            "spec": "Write the spec file in the repo and call submit_spec with its acceptance criteria.",
            "plan": "Write the plan file and call submit_plan with tasks linked to acceptance criteria.",
            "checks_passed": f"Commit, push branch '{run['branch']}', then call run_quality_checks with the commit sha.",
            "review_passed": "Review the change with the checklist and call submit_review.",
            "pull_request": "Open the pull request (or reuse the existing one) and call record_pull_request.",
        }
        parts = [f"Stage '{stage.id}' ({stage.title}), agent: {stage.agent or 'conductor'}."]
        open_changes = [c for c in data.get("change_requests", []) if c["status"] == "open"]
        if open_changes:
            parts.append("Open change requests to apply: " + " | ".join(c["text"] for c in open_changes))
        feedback = [f for f in data.get("feedback", []) if f["back_to"] == stage.id and not f.get("addressed")]
        if feedback:
            parts.append("Reviewer feedback to address: " + " | ".join(f["comment"] or "(no comment)" for f in feedback))
        parts += [hints[m] for m in missing]
        if not missing:
            parts.append(f"Requirements met. Call advance_stage with from_stage='{stage.id}'.")
        return " ".join(parts)

    # ----------------------------------------------------------- lifecycle
    def start_run(self, member: Member, title: str, idea: str, repo_url: str, base_branch: str = "main",
                  client_key: str | None = None) -> dict[str, Any]:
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
                "current_stage": self.pipeline.stages[0].id, "data": {},
            }
            self.store.insert_run(conn, run)
            self._event(conn, run, "run_started", member, {"title": title, "idea": idea, "repo_url": repo_url,
                                                           "branch": run["branch"]},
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
            self._event(conn, run, "stage_completed", member, {"summary": summary[:2000]})
            nxt = self.pipeline.next_stage(from_stage)
            self._enter_stage(conn, run, nxt, member, notifications)
            self.store.update_run(conn, run)
        self._send(notifications)
        return {"current_stage": run["current_stage"], "status": run["status"], "next_step": self.guidance(run)}

    def _enter_stage(self, conn, run: dict[str, Any], stage: StageDef, actor: Member | str, notifications: list) -> None:
        run["current_stage"] = stage.id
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
        if member.name == run["owner"]:
            self._deny(member, f"approve '{stage.title}'", "You started this build, so you cannot approve it.", run["id"])
        if decision == "reject" and not (comment or "").strip():
            raise HarnessError("A rejection needs a comment explaining what to change.")
        notifications: list[dict] = []
        with self.store.tx() as conn:
            approval = self.store.get_approval(approval_id, conn)
            run = self._load(conn, approval["run_id"])
            if approval["status"] != "pending":
                raise HarnessError(f"Approval {approval_id} is already {approval['status']}.")
            status = "approved" if decision == "approve" else "rejected"
            self.store.decide_approval(conn, approval_id, status, member.name, comment)
            self._event(conn, run, f"approval_{status}", member, {"approval_id": approval_id, "gate": stage.title,
                                                                  "comment": comment})
            if status == "approved":
                self._enter_stage(conn, run, self.pipeline.next_stage(stage.id), member, notifications)
            else:
                run["data"].setdefault("feedback", []).append(
                    {"gate": stage.id, "back_to": stage.on_reject, "by": member.name, "comment": comment, "at": now()}
                )
                self._invalidate_from(run, stage.on_reject)
                self._enter_stage(conn, run, self.pipeline.stage(stage.on_reject), member, notifications)
            self.store.update_run(conn, run)
        self._send(notifications)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    def _invalidate_from(self, run: dict[str, Any], stage_id: str) -> None:
        """Going back to a stage clears the results of that stage and every later stage,
        so they must be produced again. The pull request is kept and updated."""
        start = self.pipeline.index(stage_id)
        for stage in self.pipeline.stages[start:]:
            for requirement in stage.requires:
                if requirement in ("spec", "plan", "checks_passed", "review_passed"):
                    run["data"].pop({"checks_passed": "checks", "review_passed": "review"}.get(requirement, requirement), None)

    def request_change(self, member: Member, run_id: str, text: str) -> dict[str, Any]:
        self._require(member, "request_change", "request a change", run_id)
        text = text.strip()
        if not (5 <= len(text) <= 2000):
            raise HarnessError("Describe the change in 5-2000 characters.")
        notifications: list[dict] = []
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] == COMPLETED:
                raise HarnessError("The run is finished. Start a new build for further changes.")
            pending = self.store.pending_approval(run_id, conn)
            if pending:
                self.store.decide_approval(conn, pending["id"], "cancelled", member.name, "Superseded by a change request")
            change = {"id": len(run["data"].get("change_requests", [])) + 1, "text": text, "by": member.name,
                      "status": "open", "at": now()}
            run["data"].setdefault("change_requests", []).append(change)
            self._event(conn, run, "change_requested", member, {"change_id": change["id"], "text": text})
            target = self.pipeline.change_request_stage
            self._invalidate_from(run, target)
            self._enter_stage(conn, run, self.pipeline.stage(target), member, notifications)
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"], "change_id": change["id"]}

    def escalate(self, actor: Member | str, run_id: str, reason: str) -> None:
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] in (ESCALATED, COMPLETED):
                return
            run["status"] = ESCALATED
            self._event(conn, run, "run_escalated", actor, {"reason": reason[:2000]})
            self.store.update_run(conn, run)
        self.notifier.notify(key=f"{run_id}:escalated:{secrets.token_hex(3)}", run_id=run_id,
                             title="Build needs help", text=f"'{run['title']}' stopped: {reason[:300]}")

    def resume(self, member: Member, run_id: str, note: str = "") -> dict[str, Any]:
        self._require(member, "resume_run", "resume a build", run_id)
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            if run["status"] != ESCALATED:
                raise HarnessError("Only escalated runs can be resumed.")
            run["status"] = ACTIVE
            if "checks" in run["data"]:
                run["data"]["checks"]["failed_attempts"] = 0
            self._event(conn, run, "run_resumed", member, {"note": note[:1000]})
            self.store.update_run(conn, run)
        return {"status": run["status"], "current_stage": run["current_stage"]}

    # ------------------------------------------------------- stage results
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

    def submit_spec(self, member: Member, run_id: str, spec_path: str, criteria: list[AcceptanceCriterion]) -> dict:
        path = validate_repo_path(spec_path)
        validate_spec(criteria, self.pipeline.scope)
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "spec")
            run["data"]["spec"] = {"path": path, "acceptance_criteria": [c.model_dump() for c in criteria]}
            for change in run["data"].get("change_requests", []):
                if change["status"] == "open":
                    change["status"] = "applied"
            self._event(conn, run, "spec_submitted", member, run["data"]["spec"])
            self.store.update_run(conn, run)
            return {"next_step": self.guidance(run)}

    def submit_plan(self, member: Member, run_id: str, plan_path: str, tasks: list[Task]) -> dict:
        path = validate_repo_path(plan_path)
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "plan")
            spec = run["data"].get("spec")
            if not spec:
                raise HarnessError("No spec yet. The spec must be submitted before the plan.")
            validate_plan(tasks, [c["id"] for c in spec["acceptance_criteria"]], self.pipeline.scope)
            run["data"]["plan"] = {"path": path, "tasks": [t.model_dump() for t in tasks]}
            self._event(conn, run, "plan_submitted", member, run["data"]["plan"])
            self.store.update_run(conn, run)
            return {"next_step": self.guidance(run)}

    def checks_context(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HarnessError(f"Unknown run '{run_id}'.")
        self._require_stage(run, "checks_passed")
        if not run["data"].get("repo_profile"):
            raise HarnessError("No repo profile. The repo scan must run first.")
        return run

    def record_checks(self, member: Member, run_id: str, sha: str, outcome: dict[str, Any]) -> dict[str, Any]:
        escalate_reason = None
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "checks_passed")
            checks = run["data"].setdefault("checks", {"failed_attempts": 0})
            checks.update({"sha": sha, "passed": outcome["passed"], "summary": outcome["summary"], "at": now()})
            if not outcome["passed"]:
                checks["failed_attempts"] = checks.get("failed_attempts", 0) + 1
            attempts_left = max(self.pipeline.checks.max_retries - checks["failed_attempts"], 0)
            self._event(conn, run, "checks_passed" if outcome["passed"] else "checks_failed", member,
                        {"sha": sha, "summary": outcome["summary"], "results": outcome["results"],
                         "failed_attempts": checks["failed_attempts"]})
            if not outcome["passed"] and checks["failed_attempts"] > self.pipeline.checks.max_retries:
                escalate_reason = f"Checks still failing after {self.pipeline.checks.max_retries} fix attempts: {outcome['summary']}"
            self.store.update_run(conn, run)
        if escalate_reason:
            self.escalate(SYSTEM, run_id, escalate_reason)
        return {
            "passed": outcome["passed"],
            "summary": outcome["summary"],
            "results": outcome["results"],
            "fix_attempts_left": attempts_left,
            "escalated": bool(escalate_reason),
            "next_step": "Stop. A human must help; the run is escalated." if escalate_reason else self.guidance(
                self.store.get_run(run_id)),
        }

    def submit_review(self, member: Member, run_id: str, checklist: dict[str, bool], findings: list[str]) -> dict:
        required = ("acceptance_criteria_tested", "conventions_followed", "security_ok", "no_secrets")
        missing = [k for k in required if k not in checklist]
        if missing:
            raise HarnessError(f"Review checklist must include: {', '.join(missing)}.")
        passed = all(checklist[k] for k in required)
        with self.store.tx() as conn:
            run = self._load(conn, run_id)
            self._require_stage(run, "review_passed")
            run["data"]["review"] = {"passed": passed, "checklist": checklist, "findings": findings[:50]}
            self._event(conn, run, "review_passed" if passed else "review_failed", member, run["data"]["review"])
            if not passed:
                # Send the work back to the build stage to fix the findings.
                build_stage = next((s for s in self.pipeline.stages if s.id == "build"), None)
                if build_stage:
                    run["data"].setdefault("feedback", []).append(
                        {"gate": "review", "back_to": "build", "by": member.actor,
                         "comment": "; ".join(findings)[:2000], "at": now()})
                    self._invalidate_from(run, "build")
                    self._enter_stage(conn, run, build_stage, member, [])
            self.store.update_run(conn, run)
            return {"passed": passed, "current_stage": run["current_stage"], "next_step": self.guidance(run)}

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
            self._event(conn, run, "agent_note", member, {"message": message[:2000]})
