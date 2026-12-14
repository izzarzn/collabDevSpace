"""The three projections of a run, rebuilt from raw/ at any time.

- project_ui_manifest   (fast lane)       events -> the 5-step dashboard model
- project_dev_report    (fast lane)       events + synthesis cache -> developer Markdown report
- project_stakeholder_summary (synthesis) ui_manifest + dev_report -> plain-English summary
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .llm import LLMClient

log = logging.getLogger("buildroom.views")

STEPS = ("Discovery", "Development", "Testing", "Validation", "PR")
STAGE_STEPS = {
    "intake": "Discovery", "repo_scan": "Discovery", "scope": "Discovery", "spec": "Discovery",
    "gate_spec": "Discovery", "plan": "Discovery", "gate_plan": "Discovery",
    "build": "Development", "quality": "Testing", "review": "Validation", "gate_preview": "Validation",
    "pull_request": "PR", "gate_release": "PR", "done": "PR",
}
ENTRY_EVENTS = {
    "spec_submitted": ("spec", "Discovery"), "plan_submitted": ("plan", "Discovery"),
    "checks_completed": ("checks", "Testing"), "checks_passed": ("checks", "Testing"),
    "checks_failed": ("checks", "Testing"), "security_passed": ("security", "Testing"),
    "security_failed": ("security", "Testing"), "review_passed": ("review", "Validation"),
    "review_failed": ("review", "Validation"), "pull_request_recorded": ("pull_request", "PR"),
}
BACK_TRIGGERS = {"approval_rejected", "review_failed", "change_requested"}
# Progress events of a check attempt; checks_completed carries their outcome.
CHECK_PROGRESS = {"checks_started", "check_step"}
RUN_STATUS = {
    "run_started": "active", "approval_requested": "waiting_approval", "approval_approved": "active",
    "approval_rejected": "active", "change_requested": "active", "run_escalated": "escalated",
    "run_resumed": "active", "run_completed": "completed", "run_cancelled": "cancelled", "run_paused": "paused", "triage_started": "triage",
}
SYNTHESIS_PENDING = "Synthesis in progress..."
# Statuses that only an explicit event (routing, resume, pause, terminate...) ends; gate and feedback
# events that happen meanwhile leave them unchanged.
STICKY_STATUSES = {"triage", "escalated", "paused"}
SOFT_EVENTS = {"approval_requested", "approval_approved", "approval_rejected", "change_requested"}


def _status_after(event: dict[str, Any], status: str) -> str:
    etype = event.get("type", "")
    if etype in ("run_unpaused", "run_resumed"):
        return (event.get("payload") or {}).get("status") or "active"
    if etype == "feedback_routed":
        return (event.get("payload") or {}).get("status", status)
    if etype in SOFT_EVENTS and status in STICKY_STATUSES:
        return status
    return RUN_STATUS.get(etype, status)


def _one_line(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def _cell(value: Any, limit: int = 120) -> str:
    return _one_line(value, limit).replace("|", "\\|") or "-"


def _severity_line(counts: dict[str, Any] | None) -> str:
    counts = counts or {}
    return ", ".join(f"{_cell(counts.get(s, 0))} {s}" for s in ("critical", "high", "medium"))


def _scan_seconds(durations: dict[str, Any] | None) -> float | None:
    """Total seconds the KODEM commands ran, as timed by the agent."""
    values = [v for v in (durations or {}).values() if isinstance(v, (int, float))]
    return round(sum(values), 1) if values else None


def _checks_passed(event: dict[str, Any]) -> bool:
    payload = event.get("payload") or {}
    return bool(payload["passed"]) if "passed" in payload else event["type"] == "checks_passed"


def _entry_summary(kind: str, payload: dict[str, Any], event: dict[str, Any]) -> str:
    if kind == "spec":
        return f"{len(payload.get('acceptance_criteria', []))} acceptance criteria"
    if kind == "plan":
        return f"{len(payload.get('tasks', []))} tasks"
    if kind == "checks":
        tests = payload.get("tests") or {}
        counts = f" ({tests.get('passed')} passed, {tests.get('failed')} failed)" if tests.get("passed") is not None else ""
        return _one_line(payload.get("summary", "")) + counts
    if kind == "review":
        return "Review passed" if payload.get("passed") else f"{len(payload.get('findings', []))} finding(s)"
    if kind == "security":
        blocking = len(payload.get("blocking", []))
        return "Security scan: no new blocking findings" if payload.get("passed") else \
            f"Security scan: {blocking} new blocking finding(s)"
    return f"Pull request #{payload.get('number')}"


# ---------------------------------------------------------------- manifest
def project_ui_manifest(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Reduce the raw event log into the 5 dashboard steps. Pure and deterministic."""
    steps = {name: {"name": name, "status": "todo", "attempts": 0, "triggered_by": None, "summary": "",
                    "entries": [], "artifact_refs": []} for name in STEPS}
    step_trigger_seq = dict.fromkeys(STEPS, 0)
    run: dict[str, Any] = {"id": None, "title": "", "idea": "", "branch": "", "repo_url": ""}
    entries: dict[str, dict[str, Any]] = {}
    status, current, pending_trigger, seq = "active", None, None, 0
    build_trigger: str | None = None
    criteria: list[dict[str, str]] = []
    feedback: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    security: dict[str, Any] | None = None
    testing_failed = False
    review: dict[str, Any] | None = None
    pull_request: dict[str, Any] | None = None
    approvals = 0

    def set_trigger(step: str, value: str | None, at: int) -> None:
        if value and at >= step_trigger_seq[step]:
            steps[step]["triggered_by"], step_trigger_seq[step] = value, at

    for event in sorted(events, key=lambda e: e["seq"]):
        seq, etype = event["seq"], event.get("type", "")
        payload = event.get("payload") or {}
        run["id"] = run["id"] or event.get("run_id")
        status = _status_after(event, status)

        step = STAGE_STEPS.get(event.get("stage") or "")
        if step and (step != current or (etype == "stage_started" and pending_trigger)):
            steps[step]["attempts"] += 1
            set_trigger(step, pending_trigger, seq)
            pending_trigger = None
            current = step

        if etype == "run_started":
            run.update({k: payload.get(k, "") for k in ("title", "idea", "branch", "repo_url")})
        elif etype in BACK_TRIGGERS:
            if not payload.get("triage"):  # before triage existed every back trigger returned to build or earlier
                pending_trigger = build_trigger = f"{etype}#{seq}"
                for prior in steps["Development"]["entries"]:
                    if prior["status"] == "active":
                        prior.update(status="superseded", superseded_by=build_trigger)
            if etype != "review_failed":
                feedback.append({"type": etype, "seq": seq, "by": event.get("actor"),
                                 "text": _one_line(payload.get("comment") or payload.get("text"), 500),
                                 "gate": payload.get("gate")})
        elif etype == "feedback_routed" and payload.get("moved_to"):
            pending_trigger = build_trigger = f"{etype}#{seq}"
            for prior in steps["Development"]["entries"]:
                if prior["status"] == "active":
                    prior.update(status="superseded", superseded_by=build_trigger)
        elif etype == "approval_approved":
            approvals += 1
        elif etype == "entries_superseded":
            for entry_id in payload.get("entries", []):
                if entry_id in entries:
                    entries[entry_id].update(status="superseded", superseded_by=payload.get("triggered_by"))

        if etype in ENTRY_EVENTS:
            kind, entry_step = ENTRY_EVENTS[etype]
            for prior in steps[entry_step]["entries"]:
                if prior["kind"] == kind and prior["status"] == "active":
                    prior.update(status="superseded", superseded_by=payload.get("id") or f"seq#{seq}")
            entry = {
                "id": payload.get("id") or f"{kind}-seq{seq}", "kind": kind, "seq": seq,
                "status": payload.get("status", "active"), "triggered_by": payload.get("triggered_by"),
                "summary": _entry_summary(kind, payload, event), "artifact_refs": list(payload.get("artifact_refs", [])),
            }
            steps[entry_step]["entries"].append(entry)
            entries[entry["id"]] = entry
            set_trigger(entry_step, entry["triggered_by"], seq)
            for ref in entry["artifact_refs"]:
                if ref not in steps[entry_step]["artifact_refs"]:
                    steps[entry_step]["artifact_refs"].append(ref)
            if kind == "spec":
                criteria = [{"id": c.get("id"), "text": c.get("text")} for c in payload.get("acceptance_criteria", [])]
            elif kind == "checks":
                results = {r.get("name"): r.get("status") for r in payload.get("results", [])}
                checks.append({"attempt": payload.get("attempt") or len(checks) + 1, "seq": seq,
                               "sha": payload.get("sha"), "passed": _checks_passed(event),
                               "summary": payload.get("summary"), "tests": payload.get("tests"),
                               "secret_scan": results.get("secrets", "not_run"),
                               "changed_files": len(payload.get("changed_files", []))})
                testing_failed = not checks[-1]["passed"]
            elif kind == "security":
                security = {"passed": bool(payload.get("passed")), "sha": payload.get("sha"),
                            "counts": payload.get("counts"), "new_counts": payload.get("new_counts"),
                            "blocking": len(payload.get("blocking", [])), "timing": payload.get("timing"),
                            "scan_s": _scan_seconds(payload.get("scan_durations"))}
                testing_failed = not security["passed"]
            elif kind == "review":
                review = {"passed": bool(payload.get("passed")), "findings": list(payload.get("findings", []))[:20]}
            elif kind == "pull_request":
                pull_request = {"url": payload.get("url"), "number": payload.get("number")}

        if etype == "stage_completed" and event.get("stage") == "build":
            builds = steps["Development"]["entries"]
            entry_id = f"build-v{len(builds) + 1}"
            trigger = build_trigger or (builds[-1]["id"] if builds else "initial")
            build_trigger = None
            for prior in builds:
                if prior["status"] == "active":
                    prior.update(status="superseded", superseded_by=entry_id)
            entry = {"id": entry_id, "kind": "build", "seq": seq, "status": "active", "triggered_by": trigger,
                     "summary": _one_line(payload.get("summary"), 200) or "Build completed", "artifact_refs": []}
            builds.append(entry)
            entries[entry_id] = entry
            set_trigger("Development", trigger, seq)

    current_index = STEPS.index(current) if current else -1
    for i, name in enumerate(STEPS):
        step = steps[name]
        if status == "completed" or i < current_index:
            step["status"] = "done"
        elif i == current_index:
            step["status"] = {"waiting_approval": "waiting", "escalated": "escalated",
                              "cancelled": "cancelled", "paused": "paused"}.get(status, "active")
            if name == "Testing" and testing_failed and step["status"] == "active":
                step["status"] = "failed"
        step["summary"] = step["entries"][-1]["summary"] if step["entries"] else ""

    artifacts = sorted({ref for s in steps.values() for ref in s["artifact_refs"]})
    return {
        "schema": 1, "seq": seq, "run": run, "status": status, "current_step": current,
        "steps": [steps[name] for name in STEPS],
        "acceptance_criteria": criteria,
        "checks": {"attempts": len(checks), "failed_attempts": sum(not c["passed"] for c in checks),
                   "last": checks[-1] if checks else None},
        "security": security,
        "review": review, "pull_request": pull_request, "approvals": approvals,
        "feedback": feedback, "artifacts": artifacts,
    }


# -------------------------------------------------------------- dev report
def project_dev_report(events: list[dict[str, Any]], synthesis_cache: dict[str, Any] | None) -> str:
    """Strict Markdown report built from hard facts, plus the latest accepted synthesis prose."""
    events = sorted(events, key=lambda e: e["seq"])
    by_type: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        by_type.setdefault(e.get("type", ""), []).append(e)
    started = (by_type.get("run_started") or [{}])[0].get("payload") or {}
    checks = by_type.get("checks_completed", []) + by_type.get("checks_passed", []) + by_type.get("checks_failed", [])
    checks.sort(key=lambda e: e["seq"])
    last_seq = events[-1]["seq"] if events else 0
    status = "active"
    for e in events:
        status = _status_after(e, status)

    out = [f"# Developer report: {_one_line(started.get('title') or 'Untitled build', 120)}", ""]
    out += [f"- Run: `{_one_line(events[0].get('run_id') if events else '')}`",
            f"- Branch: `{_one_line(started.get('branch'))}`",
            f"- Status: {status}",
            f"- Last event: #{last_seq}", ""]

    out += ["## Commands", ""]
    scans = by_type.get("repo_scanned", [])
    if scans:
        commands = (scans[-1].get("payload") or {}).get("commands") or {}
        out += [f"- Detected stack: {', '.join(map(str, (scans[-1]['payload'] or {}).get('stack', []))) or 'unknown'}"]
        out += [f"- `{_one_line(name)}`: `{_one_line(' '.join(map(str, argv)))}`" for name, argv in commands.items()]
    if checks:
        last = checks[-1].get("payload") or {}
        out += ["", f"Latest check run (attempt {last.get('attempt', len(checks))}, commit "
                    f"`{_one_line(last.get('sha'))[:12]}`):", "",
                "| Check | Policy | Command | Status | Reason | Exit | Duration (s) | Log |",
                "|---|---|---|---|---|---|---|---|"]
        for r in last.get("results", []):
            log_ref = r.get("log_ref")
            link = f"[{log_ref}](../raw/artifacts/{log_ref})" if log_ref else "-"
            out.append(f"| {_cell(r.get('name'))} | {_cell(r.get('policy'))} | `{_cell(r.get('command'))}` | "
                       f"{_cell(r.get('status'))} | {_cell(r.get('reason'))} | {_cell(r.get('exit_code'))} | "
                       f"{_cell(r.get('duration_s'))} | {link} |")
        not_run = [f"{r.get('name')} ({r.get('reason') or 'skipped'})" for r in last.get("results", [])
                   if r.get("status") == "skipped"]
        if not_run:
            out += ["", f"Not run: {_one_line(', '.join(not_run))}."]
    if not scans and not checks:
        out.append("No commands run yet.")
    out.append("")

    out += ["## Files", "", "### Referenced", ""]
    referenced = []
    for kind in ("spec_submitted", "plan_submitted"):
        for e in by_type.get(kind, []):
            p = e.get("payload") or {}
            referenced.append(f"- `{_one_line(p.get('path'))}` ({_one_line(p.get('id') or kind)})")
    out += referenced or ["None yet."]
    out += ["", "### Modified (latest check run)", ""]
    changed = (checks[-1].get("payload") or {}).get("changed_files", []) if checks else []
    out += [f"- {_one_line(f.get('status'))} `{_one_line(f.get('path'))}`" for f in changed] or ["None captured yet."]
    out.append("")

    out += ["### Quality config changed (latest check run)", ""]
    config = (checks[-1].get("payload") or {}).get("config_changes", []) if checks else []
    out += [f"- `{_one_line(p)}`" for p in config] or ["None."]
    out.append("")

    out += ["## Test metrics", ""]
    if checks:
        out += ["| Attempt | Commit | Result | Passed | Failed | Skipped | Source |", "|---|---|---|---|---|---|---|"]
        for e in checks:
            p = e.get("payload") or {}
            t = p.get("tests") or {}
            out.append(f"| {_cell(p.get('attempt'))} | `{_cell(p.get('sha'))[:12]}` | "
                       f"{'passed' if _checks_passed(e) else 'failed'} | {_cell(t.get('passed'))} | "
                       f"{_cell(t.get('failed'))} | {_cell(t.get('skipped'))} | {_cell(t.get('source'))} |")
        failed_cases = ((checks[-1].get("payload") or {}).get("tests") or {}).get("failed_cases") or []
        if failed_cases:
            out += ["", "Failing tests in the latest run:", ""] + [f"- `{_one_line(c)}`" for c in failed_cases]
    else:
        out.append("No checks run yet.")
    out.append("")

    out += ["## Secret scan", ""]
    if checks:
        scan = next((r for r in (checks[-1].get("payload") or {}).get("results", []) if r.get("name") == "secrets"), None)
        out.append({"passed": "Clean: no secrets found.", "failed": "**Secrets detected.** See the secrets log.",
                    "skipped": "Not run (scanner not available)."}.get((scan or {}).get("status"), "Not run."))
    else:
        out.append("Not run yet.")
    out.append("")

    out += ["## Security scan (KODEM)", ""]
    baseline = (by_type.get("security_baseline_recorded") or [None])[-1]
    security_scans = by_type.get("security_passed", []) + by_type.get("security_failed", [])
    if baseline:
        b = baseline.get("payload") or {}
        out.append(f"- Baseline (base commit `{_one_line(b.get('sha'))[:12]}`): {_severity_line(b.get('counts'))}"
                   + (f"; KODEM scan {_scan_seconds(b.get('scan_durations'))}s" if b.get("scan_durations") else ""))
    if security_scans:
        s = max(security_scans, key=lambda e: e["seq"]).get("payload") or {}
        out += [f"- Latest scan (commit `{_one_line(s.get('sha'))[:12]}`): "
                f"{'passed' if s.get('passed') else '**failed**'}; all {_severity_line(s.get('counts'))}; "
                f"new {_severity_line(s.get('new_counts'))}; failed rounds {_cell(s.get('failed_rounds'))}"]
        if s.get("blocking"):
            out += ["", "| Severity | Scan | Id | Where | Fix |", "|---|---|---|---|---|"]
            for f in s["blocking"]:
                where = f"{f.get('package')}@{f.get('version')}" if f.get("package") else \
                    f"{f.get('file')}:{f.get('line') if f.get('line') is not None else ''}"
                fix = f.get("fixed_version") or f.get("fix")
                out.append(f"| {_cell(f.get('severity'))} | {_cell(f.get('scan'))} | {_cell(f.get('id'))} | "
                           f"{_cell(where)} | {_cell(fix)} |")
        out += ["", "Rounds (seconds; fix = failed scan to fix pushed, checks = all check attempts until they pass, "
                    "rescan = checks passed to scan submitted, KODEM = the scanner itself):", "",
                "| Round | Commit | Result | Fix | Checks | Rescan | KODEM | Total |", "|---|---|---|---|---|---|---|---|"]
        for i, e in enumerate(sorted(security_scans, key=lambda e: e["seq"]), 1):
            p = e.get("payload") or {}
            t = p.get("timing") or {}
            check_time = f"{t['checks_s']} ({t.get('check_attempts')}x)" if "checks_s" in t else None
            out.append(f"| {i} ({_cell(t.get('round'))}) | `{_cell(p.get('sha'))[:12]}` | "
                       f"{'passed' if p.get('passed') else 'failed'} | {_cell(t.get('fix_s'))} | {_cell(check_time)} | "
                       f"{_cell(t.get('rescan_s', t.get('scan_s')))} | {_cell(_scan_seconds(p.get('scan_durations')))} | "
                       f"{_cell(t.get('total_s', t.get('scan_s')))} |")
    if not baseline and not security_scans:
        out.append("Not run yet.")
    out.append("")

    out += ["## UI check (local, builder)", ""]
    ui_checks = by_type.get("ui_check_recorded", [])
    if ui_checks:
        p = max(ui_checks, key=lambda e: e["seq"]).get("payload") or {}
        files = p.get("ui_files") or []
        out.append(f"Commit `{_cell(p.get('sha'))[:12]}`: {_cell(p.get('outcome'))}"
                   f"{f' ({len(files)} UI file(s))' if files else ''}.")
        if p.get("results"):
            out += ["", "| AC | Method | Result | Url | Steps | Expected | Observed | Console errors | Note |",
                    "|---|---|---|---|---|---|---|---|---|"]
            out += [f"| {_cell(e.get('ac_id'))} | {_cell(e.get('method'))} | {_cell(e.get('result'))} "
                    f"| {_cell(e.get('url') or '-')} | {len(e.get('steps') or []) or '-'} "
                    f"| {_cell(e.get('expected') or '-')} | {_cell(e.get('observed') or '-')} "
                    f"| {_cell('; '.join(e.get('console_errors') or []) or '-')} "
                    f"| {_cell(e.get('note') or e.get('blocked_reason') or '-')} |" for e in p["results"]]
    else:
        out.append("None recorded.")
    out.append("")

    out += ["## UI evidence (review)", ""]
    reviews = by_type.get("review_passed", []) + by_type.get("review_failed", [])
    evidence = (max(reviews, key=lambda e: e["seq"]).get("payload") or {}).get("ui_evidence", []) if reviews else []
    if evidence:
        out += ["| AC | Method | Source | Result | Steps | Expected | Observed | Console errors | Note |",
                "|---|---|---|---|---|---|---|---|---|"]
        out += [f"| {_cell(e.get('ac_id'))} | {_cell(e.get('method'))} | {_cell(e.get('source') or '-')} "
                f"| {_cell(e.get('result'))} | {len(e.get('steps') or []) or '-'} | {_cell(e.get('expected') or '-')} "
                f"| {_cell(e.get('observed') or '-')} | {_cell('; '.join(e.get('console_errors') or []) or '-')} "
                f"| {_cell(e.get('note') or e.get('blocked_reason') or '-')} |"
                for e in evidence]
    else:
        out.append("None recorded.")
    out.append("")

    out += ["## Patches and logs", ""]
    refs = sorted({ref for e in [*checks, *security_scans] for ref in (e.get("payload") or {}).get("artifact_refs", [])}
                  | ({(baseline.get("payload") or {}).get("artifact_ref")} if baseline else set())
                  - {None})
    out += [f"- [{ref}](../raw/artifacts/{ref})" for ref in refs] or ["None yet."]
    out.append("")

    out += ["## Versions", ""]
    versions = [e for e in events if e.get("type") in ENTRY_EVENTS and (e.get("payload") or {}).get("id")]
    superseded = {}
    for e in by_type.get("entries_superseded", []):
        for entry_id in (e.get("payload") or {}).get("entries", []):
            superseded[entry_id] = (e.get("payload") or {}).get("triggered_by")
    latest_by_kind = {}
    for e in versions:
        latest_by_kind[ENTRY_EVENTS[e["type"]][0]] = e["payload"]["id"]
    for e in versions:
        p = e["payload"]
        state = "superseded" if p["id"] in superseded or latest_by_kind[ENTRY_EVENTS[e["type"]][0]] != p["id"] else "active"
        out.append(f"- {_one_line(p['id'])}: {state}, triggered by {_one_line(p.get('triggered_by') or '-')}"
                   + (f", superseded by {_one_line(superseded[p['id']])}" if p["id"] in superseded else ""))
    if not versions:
        out.append("None yet.")
    out.append("")

    out += ["## Decisions & Remediation", ""]
    prose = (synthesis_cache or {}).get("decisions")
    if prose:
        out += [str(prose).strip(), "", f"_Synthesized from events up to #{synthesis_cache.get('seq')}._"]
    else:
        out.append(SYNTHESIS_PENDING)
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------- synthesis
DEV_SYSTEM_PROMPT = (
    "You write the 'Decisions & Remediation' section of a developer report for an automated feature build. "
    "Use only facts present in the events JSON you are given. In 3-8 short Markdown bullet points explain the key "
    "decisions (scope, assumptions, approvals, rejections, change requests) and how each failure (checks, review) "
    "was remediated. Do not invent facts. Output only the bullet points."
)
STAKEHOLDER_SYSTEM_PROMPT = (
    "You write a short status summary of a software feature build for non-technical stakeholders. "
    "Use only the manifest and developer report provided. Write plain English in three sections with these exact "
    "headings: '## Outcome', '## Issues caught along the way', '## Verification'. Describe outcomes, edge cases or "
    "problems that were caught, and whether the work is verified. Never include file paths, file names, code, shell "
    "commands, commit hashes, URLs, log output or stack traces. Keep it under 200 words."
)


def _digest(events: list[dict[str, Any]], limit: int = 30_000) -> str:
    def trim(value: Any) -> Any:
        if isinstance(value, str):
            return _one_line(value, 400)
        if isinstance(value, dict):
            return {k: trim(v) for k, v in value.items() if k not in ("passed_cases", "changed_files")}
        if isinstance(value, list):
            return [trim(v) for v in value[:20]]
        return value

    rows = [{"seq": e["seq"], "type": e.get("type"), "actor": e.get("actor"), "stage": e.get("stage"),
             "payload": trim(e.get("payload") or {})}
            for e in events if not str(e.get("type", "")).startswith("notification_")
            and e.get("type") not in CHECK_PROGRESS][-150:]
    return json.dumps(rows, ensure_ascii=False)[-limit:]


_VOLATILE_REPORT_LINE = re.compile(r"(?m)^(?:- Last event: #\d+|_Synthesized from events up to #\d+\._)$")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dev_fingerprint(events: list[dict[str, Any]]) -> str:
    """Hash of exactly what the dev rationale is synthesized from."""
    return _sha256(_digest(events))


def stable_fingerprint(ui_manifest: dict[str, Any], dev_report: str) -> str:
    """Hash of the stakeholder inputs without the fields that change on every event."""
    manifest = json.dumps({k: v for k, v in ui_manifest.items() if k != "seq"}, sort_keys=True, ensure_ascii=False)
    return _sha256(manifest + "\0" + _VOLATILE_REPORT_LINE.sub("", dev_report))


def _template_rationale(events: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    last_failed: str | None = None
    for e in sorted(events, key=lambda e: e["seq"]):
        etype, p, actor = e.get("type", ""), e.get("payload") or {}, _one_line(e.get("actor"), 60)
        if etype == "scope_assessed":
            missing = f" (unclear: {', '.join(p.get('missing', []))})" if p.get("missing") else ""
            lines.append(f"- Scope check decided **{_one_line(p.get('decision'))}**{missing}.")
        elif etype == "clarifications_recorded" and p.get("assumptions"):
            lines.append(f"- Assumptions recorded: {_one_line('; '.join(map(str, p['assumptions'])))}.")
        elif etype in ("spec_submitted", "plan_submitted"):
            kind = "Spec" if etype == "spec_submitted" else "Plan"
            lines.append(f"- {kind} {_one_line(p.get('id'))} submitted (triggered by {_one_line(p.get('triggered_by'))}).")
        elif etype == "approval_approved":
            lines.append(f"- {_one_line(p.get('gate'))} approved by {actor}.")
        elif etype == "approval_rejected":
            redone = "" if p.get("triage") else " Affected work was superseded and redone."
            lines.append(f"- {_one_line(p.get('gate'))} rejected by {actor}: \"{_one_line(p.get('comment'))}\".{redone}")
        elif etype == "change_requested":
            lines.append(f"- Change requested by {actor}: \"{_one_line(p.get('text'))}\".")
        elif etype == "feedback_routed":
            routes = "; ".join(f"{_one_line(r.get('source'), 40)} -> {_one_line(r.get('back_to'), 40)} "
                               f"({_one_line(r.get('reason'), 160)})" for r in p.get("routes", []))
            moved = f" The build returned to {_one_line(p.get('moved_to'))}." if p.get("moved_to") else ""
            lines.append(f"- Triage ({_one_line(p.get('routed_by'))}) routed the feedback: {routes}.{moved}")
        elif etype in ("checks_completed", "checks_passed", "checks_failed"):
            attempt = p.get("attempt", "?")
            if _checks_passed(e):
                fixed = f" after fixing: {last_failed}" if last_failed else ""
                lines.append(f"- Checks attempt {attempt} passed{fixed}.")
                last_failed = None
            else:
                last_failed = _one_line(p.get("summary"))
                lines.append(f"- Checks attempt {attempt} failed: {last_failed}")
        elif etype == "review_failed":
            lines.append(f"- Review found issues: {_one_line('; '.join(map(str, p.get('findings', []))))}.")
        elif etype == "security_baseline_recorded":
            lines.append(f"- KODEM baseline of the base commit: {_severity_line(p.get('counts'))}.")
        elif etype == "security_failed":
            lines.append(f"- KODEM scan found {len(p.get('blocking', []))} new blocking finding(s) "
                         f"(round {_one_line(p.get('failed_rounds'))}); the Fixer must resolve them.")
        elif etype == "security_passed":
            took = (p.get("timing") or {}).get("total_s")
            lines.append("- KODEM scan passed: no new blocking findings"
                         + (f" (fix round took {took}s)." if took is not None else "."))
        elif etype == "review_passed":
            lines.append("- AI review passed the checklist.")
        elif etype == "run_escalated":
            lines.append(f"- Escalated to a human: {_one_line(p.get('reason'))}")
        elif etype == "run_resumed":
            lines.append(f"- Resumed by {actor}.")
        elif etype == "run_paused":
            lines.append(f"- Paused by {actor}.")
        elif etype == "run_unpaused":
            note = _one_line(p.get("note"))
            lines.append(f"- Resumed by {actor}" + (f": {note}" if note else "."))
        elif etype == "run_completed":
            lines.append("- Release approved; the build is complete.")
        elif etype == "run_cancelled":
            reason = _one_line(p.get("reason"))
            lines.append(f"- Terminated by {actor}" + (f": {reason}" if reason else "."))
    return "\n".join(lines) or "- No decisions recorded yet."


def synthesize_dev_rationale(events: list[dict[str, Any]], llm: LLMClient | None = None) -> str:
    """'Decisions & Remediation' prose: LLM when configured, deterministic template otherwise."""
    if llm is not None:
        try:
            text = llm.complete(DEV_SYSTEM_PROMPT, _digest(events))
            if text.strip():
                return text.strip()
        except Exception as e:  # any LLM failure falls back to the template
            log.warning("Dev rationale synthesis failed (%s); using the template.", type(e).__name__)
    return _template_rationale(events)


_CODE_BLOCK = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+")
_PATH = re.compile(
    r"(?:[A-Za-z]:)?(?:[\\/]?[\w.-]+[\\/])+[\w-]+\.[A-Za-z0-9]+|(?:[\w.-]+[\\/]){2,}[\w.-]+|(?<![\w])[\\/][\w.-]+"
)
_FILE = re.compile(r"\b[\w-]+\.(?:py|js|ts|tsx|jsx|cs|java|go|rs|json|ya?ml|md|toml|lock|sh|ps1|patch|log|txt)\b")
_SHA = re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
_SHELL_LINE = re.compile(r"(?m)^\s*[$>] .*$\n?")


def _scrub_technical(text: str) -> str:
    """Stakeholder text must contain no file paths, commands or hashes, even if the LLM ignores the prompt."""
    text = _CODE_BLOCK.sub("", text)
    text = _SHELL_LINE.sub("", text)
    text = _INLINE_CODE.sub("[technical detail]", text)
    text = _URL.sub("[link]", text)
    text = _PATH.sub("[technical detail]", text)
    text = _FILE.sub("[file]", text)
    return _SHA.sub("[version]", text)


def _template_stakeholder(manifest: dict[str, Any]) -> str:
    run = manifest.get("run") or {}
    status = manifest.get("status", "active")
    step = manifest.get("current_step") or "Discovery"
    checks = manifest.get("checks") or {}
    last = checks.get("last") or {}
    review = manifest.get("review")
    pr = manifest.get("pull_request")
    where = {
        "completed": "Finished. The release was approved.",
        "waiting_approval": f"Waiting for a team member's approval ({step} step).",
        "escalated": f"Paused. The build needs help from the team ({step} step).",
        "cancelled": f"Stopped. The owner terminated the build ({step} step).",
        "paused": f"Paused by the owner ({step} step).",
        "triage": f"Deciding where the latest feedback goes ({step} step).",
    }.get(status, f"In progress ({step} step).")

    out = [f"# {_one_line(run.get('title') or 'Feature build', 120)}: status update", "", f"**Status:** {where}", "",
           "## Outcome", ""]
    criteria = manifest.get("acceptance_criteria") or []
    out += [f"- {_one_line(c.get('text'))}" for c in criteria] or ["- The scope is still being defined."]
    if pr:
        out.append("- The change is ready as a pull request" + (" and was approved for release." if status == "completed"
                                                                  else " awaiting final approval."))
    out += ["", "## Issues caught along the way", ""]
    issues = []
    if checks.get("failed_attempts"):
        fixed = " All of them were fixed." if last.get("passed") else " Work on them continues."
        issues.append(f"- Automated checks caught problems in {checks['failed_attempts']} attempt(s).{fixed}")
    for f in manifest.get("feedback") or []:
        label = "A reviewer asked for changes" if f.get("type") == "approval_rejected" else "A change was requested"
        issues.append(f"- {label}: \"{_one_line(f.get('text'), 200)}\"")
    if review and not review.get("passed"):
        issues.append(f"- The AI review raised {len(review.get('findings', []))} issue(s) that are being addressed.")
    out += issues or ["- None so far."]
    out += ["", "## Verification", ""]
    tests = last.get("tests") or {}
    if last:
        if tests.get("passed") is not None:
            out.append(f"- Automated tests: {tests.get('passed')} passed, {tests.get('failed')} failed.")
        else:
            out.append(f"- Automated checks {'passed' if last.get('passed') else 'did not pass yet'}.")
        out.append({"passed": "- Secret scan: clean.", "failed": "- Secret scan: problems found and being fixed."}.get(
            last.get("secret_scan"), "- Secret scan: not run."))
    else:
        out.append("- Automated checks have not run yet.")
    if review:
        out.append(f"- Independent AI review: {'passed' if review.get('passed') else 'found issues'}.")
    out.append(f"- Human approvals so far: {manifest.get('approvals', 0)}.")
    return "\n".join(out) + "\n"


def project_stakeholder_summary(ui_manifest: dict[str, Any], dev_report: str, llm: LLMClient | None = None) -> str:
    """Plain-English summary from the two views only (never raw logs)."""
    if llm is not None:
        manifest = {k: v for k, v in ui_manifest.items() if k != "artifacts"}
        user = (f"MANIFEST:\n{json.dumps(manifest, ensure_ascii=False)[:20_000]}\n\n"
                f"DEVELOPER REPORT:\n{dev_report[:20_000]}")
        try:
            text = llm.complete(STAKEHOLDER_SYSTEM_PROMPT, user)
            if text.strip():
                title = _one_line((ui_manifest.get("run") or {}).get("title") or "Feature build", 120)
                return _scrub_technical(f"# {title}: status update\n\n{text.strip()}\n")
        except Exception as e:
            log.warning("Stakeholder synthesis failed (%s); using the template.", type(e).__name__)
    return _scrub_technical(_template_stakeholder(ui_manifest))
