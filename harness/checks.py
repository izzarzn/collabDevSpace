"""Runs the quality checks for a commit, safely.

- Only executables on an allowlist can run, and never through a shell.
- Commands come from repo detection, not from agents.
- Secrets are removed from the environment and masked in the output.
- With a Capture, the patch, full check logs and parsed test results are saved as run artifacts.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import re
import shutil
import subprocess
import time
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
        return {**result, "status": "error", "output": message, "log": message}
    resolved = shutil.which(argv[0])
    if not resolved:
        message = f"'{argv[0]}' is not installed on the Build Room server."
        return {**result, "status": "error", "output": message, "log": message}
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
        output, status, exit_code = f"Timed out after {timeout}s.", "failed", None
    return {
        **result,
        "status": status,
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
        return None
    result = run_command("install", install, workdir, rules.timeout_seconds, secrets)
    if result["status"] == "passed" and digest:
        marker.write_text(digest)
    return result


def run_checks(workdir: Path, profile: dict[str, Any], rules: CheckRules, secrets: list[str],
               capture: Capture | None = None) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    changed_files: list[dict[str, str]] = []
    artifact_refs: list[str] = []
    logs: dict[str, str] = {}

    if capture:
        try:
            changed_files = capture_changed_files(workdir, capture.base, capture.sha)
            patch = capture_patch(workdir, capture.base, capture.sha, secrets)
            artifact_refs.append(capture.run_store.write_artifact(capture.run_id, f"attempt-{capture.attempt}.patch", patch))
        except HarnessError as e:
            log.warning("Could not capture the patch for %s: %s", capture.run_id, e)

    def record(result: dict[str, Any]) -> None:
        text = result.pop("log", "")
        logs[result["name"]] = text
        if capture:
            ref = capture.run_store.write_artifact(
                capture.run_id, f"attempt-{capture.attempt}-{result['name']}.log", text or "(no output)\n")
            result["log_ref"] = ref
            artifact_refs.append(ref)
        results.append(result)

    install = _install_if_needed(workdir, profile, rules, secrets)
    if install:
        record(install)

    if install and install["status"] != "passed":
        summary = "Dependency install failed."
    else:
        commands: dict[str, list[str]] = dict(profile.get("commands", {}))
        commands["secrets"] = ["gitleaks", "detect", "--no-git", "--source", ".", "--redact", "--no-banner", "--exit-code", "1"]

        for name in [*rules.required, *rules.optional]:
            argv = commands.get(name)
            optional = name in rules.optional
            if not argv:
                results.append({
                    "name": name, "command": None, "exit_code": None, "duration_s": 0.0,
                    "status": "skipped" if optional else "failed",
                    "output": "No command detected for this check." + ("" if optional else " This check is required."),
                })
                continue
            result = run_command(name, argv, workdir, rules.timeout_seconds, secrets)
            if optional and result["status"] == "error":
                result["status"] = "skipped"
            record(result)
        failed = [r["name"] for r in results if r["status"] in ("failed", "error")]
        summary = "All checks passed." if not failed else f"Failed: {', '.join(failed)}."

    test_result = next((r for r in results if r["name"] == "test"), None)
    return {
        "passed": summary == "All checks passed.",
        "results": results,
        "summary": summary,
        "attempt": capture.attempt if capture else None,
        "tests": _test_summary(test_result, logs.get("test", ""), changed_files),
        "changed_files": changed_files,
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
    keys = ("name", "status", "exit_code", "duration_s", "command", "log_ref")
    return {
        "results": [{k: r.get(k) for k in keys} for r in outcome.get("results", [])],
        "tests": outcome.get("tests"),
        "changed_files": outcome.get("changed_files", [])[:200],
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
        if r.get("status") in ("failed", "error"):
            item["command"] = r.get("command")
            item["exit_code"] = r.get("exit_code")
            item["output"] = digest_output(r.get("output") or "", max_chars)
        compact.append(item)
    return compact
