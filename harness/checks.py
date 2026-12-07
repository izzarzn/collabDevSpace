"""Runs the quality checks for a commit, safely.

- Only executables on an allowlist can run, and never through a shell.
- Commands come from repo detection, not from agents.
- Secrets are removed from the environment and masked in the output.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .pipeline import CheckRules
from .policy import mask_secrets

ALLOWED_EXECUTABLES = {
    "npm", "npx", "pnpm", "yarn", "node", "dotnet", "python", "python3", "pytest", "uv", "ruff",
    "mvn", "gradle", "gradlew", "go", "cargo", "gitleaks", "semgrep",
}
SECRET_ENV_PREFIXES = ("GITHUB_", "GH_", "TEAMS_", "BUILDROOM_", "AZURE_", "AWS_", "JIRA_", "ATLASSIAN_")
OUTPUT_TAIL_CHARS = 4000
ERROR_LINE = re.compile(r"error|fail|exception|assert|expected|traceback|\u2715|\u00d7", re.IGNORECASE)
MAX_ERROR_LINES = 30
TAIL_LINES = 15


def _safe_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(SECRET_ENV_PREFIXES)}
    env["CI"] = "true"  # non-interactive test runners (no watch mode)
    return env


def run_command(name: str, argv: list[str], cwd: Path, timeout: int, secrets: list[str]) -> dict[str, Any]:
    exe = Path(argv[0]).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        exe = exe.removesuffix(ext)
    result: dict[str, Any] = {"name": name, "command": " ".join(argv), "exit_code": None, "duration_s": 0.0}
    if exe not in ALLOWED_EXECUTABLES:
        return {**result, "status": "error", "output": f"'{argv[0]}' is not on the allowed executables list."}
    resolved = shutil.which(argv[0])
    if not resolved:
        return {**result, "status": "error", "output": f"'{argv[0]}' is not installed on the Build Room server."}
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [resolved, *argv[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=_safe_env(), check=False,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        status = "passed" if proc.returncode == 0 else "failed"
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        output, status, exit_code = f"Timed out after {timeout}s.", "failed", None
    return {
        **result,
        "status": status,
        "exit_code": exit_code,
        "duration_s": round(time.monotonic() - started, 1),
        "output": mask_secrets(output[-OUTPUT_TAIL_CHARS:], secrets),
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


def run_checks(workdir: Path, profile: dict[str, Any], rules: CheckRules, secrets: list[str]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    install = _install_if_needed(workdir, profile, rules, secrets)
    if install:
        results.append(install)
        if install["status"] != "passed":
            return {"passed": False, "results": results, "summary": "Dependency install failed."}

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
        results.append(result)

    failed = [r["name"] for r in results if r["status"] in ("failed", "error")]
    summary = "All checks passed." if not failed else f"Failed: {', '.join(failed)}."
    return {"passed": not failed, "results": results, "summary": summary}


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
