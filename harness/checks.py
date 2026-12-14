"""Runs the quality checks for a commit, safely.

- Only executables on an allowlist can run, and never through a shell.
- Commands come from repo detection, not from agents.
- Secrets are removed from the environment and masked in the output.
- With a Capture, the patch, full check logs and parsed test results are saved as run artifacts.
- Every step (planned checks, install, each check) is reported through `on_event` and the server log.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .pipeline import CheckRules
from .policy import HarnessError, mask_lines, mask_secrets
from .repo import capture_changed_files, capture_patch

if TYPE_CHECKING:
    from .run_store import RunStore

log = logging.getLogger("buildroom.checks")

ALLOWED_EXECUTABLES = {
    "npm", "npx", "pnpm", "yarn", "node", "dotnet", "python", "python3", "pytest", "uv", "ruff",
    "mvn", "gradle", "gradlew", "go", "cargo", "gitleaks", "semgrep",
}
SECRET_ENV_PREFIXES = ("GITHUB_", "GH_", "TEAMS_", "BUILDROOM_", "AZURE_", "AWS_", "JIRA_", "ATLASSIAN_")
OUTPUT_TAIL_CHARS = 4000
ERROR_LINE = re.compile(r"error|fail|exception|assert|expected|traceback|\u2715|\u00d7", re.IGNORECASE)
MAX_ERROR_LINES = 30
TAIL_LINES = 15
LOG_MAX_CHARS = 1_000_000
LOG_MAX_LINE_CHARS = 8_000
MAX_CASES = 50
SECRETS_COMMAND = ["gitleaks", "detect", "--no-git", "--source", ".", "--redact", "--no-banner", "--exit-code", "1"]
REQUIRED, IF_DETECTED, OPTIONAL = "required", "if_detected", "optional"
STEP_KEYS = ("name", "policy", "status", "reason", "exit_code", "duration_s", "command", "log_ref")
# Files that control lint, typecheck, test or CI behaviour: changing them can weaken the checks.
QUALITY_CONFIG = re.compile(
    r"(^|/)(setup\.cfg|\.editorconfig|\.eslintrc(\.\w+)?|eslint\.config\.[cm]?[jt]s"
    r"|\.prettierrc(\.\w+)?|prettier\.config\.[cm]?js|tsconfig(\.[\w-]+)?\.json|(jest|vitest|playwright)\.config\.[cm]?[jt]s"
    r"|\.?ruff\.toml|\.?mypy\.ini|pyrightconfig\.json|pytest\.ini|tox\.ini|sonar-project\.properties)$"
    r"|(^|/)\.github/workflows/"
)
EventSink = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True)
class Capture:
    """Where to save the evidence of one check attempt."""
    run_store: RunStore
    run_id: str
    attempt: int
    base: str
    sha: str


def _safe_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(SECRET_ENV_PREFIXES)}
    env["CI"] = "true"  # non-interactive test runners (no watch mode)
    return env


def _text(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _log(stdout: str, stderr: str, secrets: list[str]) -> str:
    out, _ = mask_lines(io.StringIO(f"=== stdout ===\n{stdout}\n=== stderr ===\n{stderr}\n"), secrets,
                        max_line_chars=LOG_MAX_LINE_CHARS, max_total_chars=LOG_MAX_CHARS)
    return out


def run_command(name: str, argv: list[str], cwd: Path, timeout: int, secrets: list[str]) -> dict[str, Any]:
    exe = Path(argv[0]).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        exe = exe.removesuffix(ext)
    result: dict[str, Any] = {"name": name, "command": " ".join(argv), "exit_code": None, "duration_s": 0.0}
    if exe not in ALLOWED_EXECUTABLES:
        message = f"'{argv[0]}' is not on the allowed executables list."
        return {**result, "status": "error", "reason": "not_allowed", "output": message, "log": message}
    resolved = shutil.which(argv[0])
    if not resolved:
        message = f"'{argv[0]}' is not installed on the Build Room server."
        return {**result, "status": "error", "reason": "not_installed", "output": message, "log": message}
    reason = None
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [resolved, *argv[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=_safe_env(), check=False,
        )
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        output = stdout + stderr
        status = "passed" if proc.returncode == 0 else "failed"
        exit_code = proc.returncode
    except subprocess.TimeoutExpired as e:
        stdout, stderr = _text(e.stdout), _text(e.stderr) + f"\nTimed out after {timeout}s."
        output, status, exit_code, reason = f"Timed out after {timeout}s.", "failed", None, "timeout"
    return {
        **result,
        "status": status,
        **({"reason": reason} if reason else {}),
        "exit_code": exit_code,
        "duration_s": round(time.monotonic() - started, 1),
        "output": mask_secrets(output[-OUTPUT_TAIL_CHARS:], secrets),
        "log": _log(stdout, stderr, secrets),
    }


def _install_if_needed(workdir: Path, profile: dict[str, Any], rules: CheckRules, secrets: list[str]) -> dict[str, Any] | None:
    """Install dependencies only when the lockfile changed since the last install."""
    install = profile.get("install")
    if not install:
        return None
    lockfile = profile.get("lockfile")
    marker = workdir.parent / f".{workdir.name}.install-hash"
    digest = hashlib.sha256((workdir / lockfile).read_bytes()).hexdigest() if lockfile and (workdir / lockfile).exists() else None
    if digest and marker.exists() and marker.read_text() == digest:
        return {"name": "install", "command": " ".join(install), "exit_code": None, "duration_s": 0.0,
                "status": "skipped", "reason": "lockfile_unchanged",
                "output": f"{lockfile} is unchanged since the last install."}
    result = run_command("install", install, workdir, rules.timeout_seconds, secrets)
    if result["status"] == "passed" and digest:
        marker.write_text(digest)
    return result


def plan_checks(profile: dict[str, Any], rules: CheckRules) -> list[dict[str, Any]]:
    """The checks of one attempt, in run order, with their policy and detected command (None = not detected)."""
    commands: dict[str, list[str]] = {**profile.get("commands", {}), "secrets": SECRETS_COMMAND}
    return [{"name": name, "policy": policy, "argv": commands.get(name)}
            for policy, names in ((REQUIRED, rules.required), (IF_DETECTED, rules.required_if_detected),
                                  (OPTIONAL, rules.optional))
            for name in names]


def _not_run(name: str, policy: str, scanned_commands: Collection[str] | None) -> dict[str, Any]:
    if policy == IF_DETECTED and scanned_commands is not None and name in scanned_commands:
        status, reason = "failed", "removed_since_scan"
        output = (f"The repo scan found a {name} command, but this commit has none. "
                  f"Restore it: {name} is mandatory once detected.")
    elif policy == REQUIRED:
        status, reason, output = "failed", "not_detected", "No command detected for this check. This check is required."
    else:
        status, reason, output = "skipped", "not_detected", "No command detected for this check."
    return {"name": name, "policy": policy, "command": None, "exit_code": None, "duration_s": 0.0,
            "status": status, "reason": reason, "output": output}


def quality_config_changes(changed_files: list[dict[str, str]]) -> list[str]:
    return [f["path"] for f in changed_files
            if QUALITY_CONFIG.search(f["path"]) or QUALITY_CONFIG.search(f.get("from", ""))][:50]


def run_checks(workdir: Path, profile: dict[str, Any], rules: CheckRules, secrets: list[str],
               capture: Capture | None = None, scanned_commands: Collection[str] | None = None,
               on_event: EventSink | None = None, should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Run install and the planned checks. `scanned_commands` are the check names the repo scan detected;
    `on_event(type, payload)` receives `checks_started` and one `check_step` per finished step.
    `should_stop()` is asked before each step; when it returns True the attempt ends with `stopped`."""
    results: list[dict[str, Any]] = []
    changed_files: list[dict[str, str]] = []
    artifact_refs: list[str] = []
    logs: dict[str, str] = {}
    label = f"{capture.run_id} attempt {capture.attempt}" if capture else "local workspace"
    planned = plan_checks(profile, rules)

    def emit(kind: str, payload: dict[str, Any]) -> None:
        if on_event:
            try:
                on_event(kind, payload)
            except Exception:  # reporting must never change the check outcome
                log.exception("Could not record %s for %s", kind, label)

    stopped = False

    def stop() -> bool:
        nonlocal stopped
        if not stopped and should_stop is not None:
            try:
                stopped = bool(should_stop())
            except Exception:  # a failing status lookup must not end the attempt
                log.exception("Could not check whether %s should stop", label)
        return stopped

    log.info("Checks started for %s: %s", label, ", ".join(
        f"{p['name']}[{p['policy']}{'' if p['argv'] else ', not detected'}]" for p in planned))
    emit("checks_started", {
        "attempt": capture.attempt if capture else None, "sha": capture.sha if capture else None,
        "install": " ".join(profile["install"]) if profile.get("install") else None,
        "checks": [{"name": p["name"], "policy": p["policy"], "command": " ".join(p["argv"]) if p["argv"] else None}
                   for p in planned],
    })

    if capture:
        try:
            changed_files = capture_changed_files(workdir, capture.base, capture.sha)
            patch = capture_patch(workdir, capture.base, capture.sha, secrets)
            artifact_refs.append(capture.run_store.write_artifact(capture.run_id, f"attempt-{capture.attempt}.patch", patch))
        except HarnessError as e:
            log.warning("Could not capture the patch for %s: %s", capture.run_id, e)

    def finish(result: dict[str, Any]) -> None:
        if "log" in result:
            text = result.pop("log")
            logs[result["name"]] = text
            if capture:
                ref = capture.run_store.write_artifact(
                    capture.run_id, f"attempt-{capture.attempt}-{result['name']}.log", text or "(no output)\n")
                result["log_ref"] = ref
                artifact_refs.append(ref)
        results.append(result)
        log.info("Check %s for %s: %s%s (policy %s, exit %s, %.1fs)", result["name"], label, result["status"],
                 f" [{result['reason']}]" if result.get("reason") else "", result.get("policy"),
                 result.get("exit_code"), result.get("duration_s") or 0.0)
        emit("check_step", {k: result[k] for k in STEP_KEYS if result.get(k) is not None})

    install = None if stop() else _install_if_needed(workdir, profile, rules, secrets)
    if install:
        finish({**install, "policy": REQUIRED})

    if stopped:
        passed, summary = False, "Stopped: the run was paused or terminated."
    elif install and install["status"] in ("failed", "error"):
        passed, summary = False, "Dependency install failed."
    else:
        for step in planned:
            if stop():
                break
            name, policy, argv = step["name"], step["policy"], step["argv"]
            if not argv:
                finish(_not_run(name, policy, scanned_commands))
                continue
            result = {**run_command(name, argv, workdir, rules.timeout_seconds, secrets), "policy": policy}
            if policy == OPTIONAL and result["status"] == "error":
                result["status"] = "skipped"
            finish(result)
        failed = [r["name"] for r in results if r["status"] in ("failed", "error")]
        not_run = [r["name"] for r in results if r["status"] == "skipped" and r["name"] != "install"]
        passed = not failed
        summary = ("All checks passed." if passed else f"Failed: {', '.join(failed)}.") \
            + (f" Not run: {', '.join(not_run)}." if not_run else "")
        if stopped:
            passed, summary = False, "Stopped: the run was paused or terminated."
    log.info("Checks finished for %s: %s", label, summary)

    test_result = next((r for r in results if r["name"] == "test"), None)
    return {
        "passed": passed,
        **({"stopped": True} if stopped else {}),
        "results": results,
        "summary": summary,
        "attempt": capture.attempt if capture else None,
        "tests": _test_summary(test_result, logs.get("test", ""), changed_files),
        "changed_files": changed_files,
        "config_changes": quality_config_changes(changed_files),
        "artifact_refs": artifact_refs,
    }


# ------------------------------------------------------------ test results
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]+$|[._-](test|spec)s?\.[A-Za-z0-9]+$|Tests?\.[A-Za-z0-9]+$"
)
_PYTEST_SUMMARY = re.compile(r"(?m)^=*\s*((?:\d+ [a-z]+(?:, )?)+) in [\d.]+s")
_JEST_SUMMARY = re.compile(r"(?m)^Tests:\s+(.+)$")
_DOTNET_SUMMARY = re.compile(r"(?:Passed|Failed)!\s+-\s+Failed:\s+(\d+),\s+Passed:\s+(\d+),\s+Skipped:\s+(\d+)")
_CARGO_SUMMARY = re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored")
_GO_CASE = re.compile(r"(?m)^\s*--- (PASS|FAIL|SKIP): (\S+)")


def parse_test_report(output: str) -> dict[str, Any] | None:
    """Pass/fail counts and case names from common test runners. None when nothing is recognised."""
    counts: dict[str, int] = {}
    passed_cases: list[str] = []
    failed_cases: list[str] = []
    source = None
    if jest := _JEST_SUMMARY.findall(output):
        source = "jest"
        for n, kind in re.findall(r"(\d+) (passed|failed|skipped|total)", jest[-1]):
            counts[kind] = int(n)
        passed_cases = re.findall(r"(?m)^\s+[✓√] (.+?)(?: \(\d+\s*ms\))?\s*$", output)
        failed_cases = re.findall(r"(?m)^\s+[✕×] (.+?)(?: \(\d+\s*ms\))?\s*$", output)
    elif pytest := _PYTEST_SUMMARY.findall(output):
        source = "pytest"
        for n, kind in re.findall(r"(\d+) (passed|failed|errors?|skipped)", pytest[-1]):
            key = "failed" if kind.startswith("error") else kind
            counts[key] = counts.get(key, 0) + int(n)
        cases = re.findall(r"(?m)^(PASSED|FAILED|ERROR) (\S+::\S+)", output)
        cases += [(s, c) for c, s in re.findall(r"(?m)^(\S+::\S+) (PASSED|FAILED|ERROR)", output)]
        for status, case in cases:
            (passed_cases if status == "PASSED" else failed_cases).append(case)
    elif dotnet := _DOTNET_SUMMARY.findall(output):
        source = "dotnet"
        counts = {"failed": sum(int(f) for f, _, _ in dotnet), "passed": sum(int(p) for _, p, _ in dotnet),
                  "skipped": sum(int(s) for _, _, s in dotnet)}
        passed_cases = re.findall(r"(?m)^\s+Passed (\S+) \[", output)
        failed_cases = re.findall(r"(?m)^\s+Failed (\S+) \[", output)
    elif cargo := _CARGO_SUMMARY.findall(output):
        source = "cargo"
        counts = {"passed": sum(int(p) for p, _, _ in cargo), "failed": sum(int(f) for _, f, _ in cargo),
                  "skipped": sum(int(s) for _, _, s in cargo)}
        for case, status in re.findall(r"(?m)^test (\S+) \.\.\. (ok|FAILED)", output):
            (passed_cases if status == "ok" else failed_cases).append(case)
    elif go := _GO_CASE.findall(output):
        source = "go"
        passed_cases = [c for s, c in go if s == "PASS"]
        failed_cases = [c for s, c in go if s == "FAIL"]
        counts = {"passed": len(passed_cases), "failed": len(failed_cases), "skipped": sum(s == "SKIP" for s, _ in go)}
    if source is None:
        return None
    passed, failed, skipped = counts.get("passed", 0), counts.get("failed", 0), counts.get("skipped", 0)
    return {
        "source": source, "passed": passed, "failed": failed, "skipped": skipped,
        "total": counts.get("total", passed + failed + skipped),
        "passed_cases": passed_cases[:MAX_CASES], "failed_cases": failed_cases[:MAX_CASES],
    }


def _test_summary(result: dict[str, Any] | None, log_text: str, changed_files: list[dict[str, str]]) -> dict[str, Any]:
    parsed = parse_test_report(log_text) if log_text else None
    if parsed:
        return parsed
    # Fallback: only the exit code is known, plus which test files the change touched.
    return {
        "source": "exit_code",
        "exit_code": result.get("exit_code") if result else None,
        "status": result.get("status") if result else "not_run",
        "passed": None, "failed": None, "skipped": None, "total": None,
        "test_files": [f["path"] for f in changed_files if _TEST_FILE.search(f["path"])][:MAX_CASES],
    }


def compact_event(outcome: dict[str, Any]) -> dict[str, Any]:
    """The small, log-free part of a checks_completed event."""
    keys = ("name", "policy", "status", "reason", "exit_code", "duration_s", "command", "log_ref")
    return {
        "results": [{k: r.get(k) for k in keys} for r in outcome.get("results", [])],
        "tests": outcome.get("tests"),
        "changed_files": outcome.get("changed_files", [])[:200],
        "config_changes": outcome.get("config_changes", []),
        "artifact_refs": outcome.get("artifact_refs", []),
    }


def digest_output(output: str, max_chars: int) -> str:
    """Shorten check output for agents: unique error-looking lines first, then the last lines."""
    if len(output) <= max_chars:
        return output
    lines = output.splitlines()
    errors = list(dict.fromkeys(line.strip() for line in lines if ERROR_LINE.search(line)))[:MAX_ERROR_LINES]
    error_text = "\n".join(errors)[: max_chars // 2]
    tail_budget = max_chars - len(error_text) - 40
    tail_text = "\n".join(lines[-TAIL_LINES:])[-tail_budget:]
    if not error_text:
        return tail_text
    return f"Error lines:\n{error_text}\n...\nLast lines:\n{tail_text}"


def compact_results(results: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    """What agents need from check results: output only for failures, shortened."""
    compact = []
    for r in results:
        item = {"name": r.get("name"), "status": r.get("status")}
        if r.get("reason"):
            item["reason"] = r["reason"]
        if r.get("status") in ("failed", "error"):
            item["command"] = r.get("command")
            item["exit_code"] = r.get("exit_code")
            item["output"] = digest_output(r.get("output") or "", max_chars)
        compact.append(item)
    return compact
