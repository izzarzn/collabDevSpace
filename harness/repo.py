"""Git operations and repo profiling.

The harness never trusts the developer's laptop for verification: it clones the
repo on the server and checks out the exact commit the agents pushed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .policy import HarnessError, mask_secrets

SAFE_BRANCH = re.compile(r"^[A-Za-z0-9._/\-]{1,200}$")
SAFE_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def _git(args: list[str], cwd: Path | None, token: str | None, timeout: int = 300) -> str:
    cmd = ["git"]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        cmd += ["-c", f"http.extraHeader=Authorization: Basic {basic}"]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = subprocess.run(
            cmd + args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env, check=False
        )
    except subprocess.TimeoutExpired as e:
        raise HarnessError(f"git {args[0]} timed out after {timeout}s") from e
    if proc.returncode != 0:
        secrets = [token] if token else []
        raise HarnessError(f"git {args[0]} failed: {mask_secrets(proc.stderr.strip()[-1500:], secrets)}")
    return proc.stdout.strip()


def validate_repo_url(url: str) -> str:
    url = url.strip()
    if url.startswith("https://") or Path(url).is_dir():
        return url
    raise HarnessError("repo_url must be an https:// Git URL (or a local path for testing).")


def sync_workspace(repo_url: str, dest: Path, ref: str, token: str | None, sha: str | None = None) -> str:
    """Clone (first time) and check out `sha` (or the tip of branch `ref`). Returns the checked-out sha."""
    if not SAFE_BRANCH.match(ref) or ref.startswith("-"):
        raise HarnessError(f"Invalid branch name '{ref}'.")
    if sha and not SAFE_SHA.match(sha):
        raise HarnessError(f"Invalid commit sha '{sha}'.")
    if not (dest / ".git").exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        _git(["clone", "--no-tags", "--quiet", repo_url, str(dest)], None, token)
    _git(["fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{ref}:refs/remotes/origin/{ref}"], dest, token)
    target = sha or f"origin/{ref}"
    if sha:
        # The commit must be on the run's branch, so agents cannot verify unrelated code.
        contained = _git(["branch", "-r", "--contains", sha], dest, None)
        if f"origin/{ref}" not in contained.split():
            raise HarnessError(f"Commit {sha} is not on branch '{ref}'. Push it to that branch first.")
    _git(["checkout", "--quiet", "--force", "--detach", target], dest, None)
    _git(["clean", "-fdq"], dest, None)
    return _git(["rev-parse", "HEAD"], dest, None)


# ------------------------------------------------------------------ profiling
LOCKFILES = {
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "package-lock.json": "npm",
}


def detect_profile(path: Path) -> dict[str, Any]:
    """Work out the stack and the build/test/lint commands from the repo's own files.

    Commands are lists of arguments (never shell strings) and only come from this
    detection, so an agent cannot make the server run arbitrary commands.
    """
    stack: list[str] = []
    commands: dict[str, list[str]] = {}
    install: list[str] | None = None
    lockfile: str | None = None

    pkg_json = path / "package.json"
    if pkg_json.exists():
        stack.append("node")
        try:
            scripts = json.loads(pkg_json.read_text(encoding="utf-8")).get("scripts", {})
        except (json.JSONDecodeError, OSError):
            scripts = {}
        pm = next((m for f, m in LOCKFILES.items() if (path / f).exists()), "npm")
        lockfile = next((f for f in LOCKFILES if (path / f).exists()), None)
        install = {
            "npm": ["npm", "ci"] if lockfile else ["npm", "install"],
            "pnpm": ["pnpm", "install", "--frozen-lockfile"],
            "yarn": ["yarn", "install", "--frozen-lockfile"],
        }[pm]
        for name in ("build", "lint"):
            if name in scripts:
                commands[name] = [pm, "run", name]
        if "test" in scripts:
            commands["test"] = [pm, "test"]

    dotnet = list(path.glob("*.sln")) or list(path.glob("*.slnx")) or list(path.glob("**/*.csproj"))[:1]
    if dotnet and not commands:
        stack.append("dotnet")
        install = ["dotnet", "restore"]
        commands = {
            "build": ["dotnet", "build", "--no-restore"],
            "test": ["dotnet", "test", "--no-build"],
            "lint": ["dotnet", "format", "--verify-no-changes", "--no-restore"],
        }

    if (path / "pyproject.toml").exists() or (path / "requirements.txt").exists():
        stack.append("python")
        if not commands:
            if (path / "uv.lock").exists():
                install, lockfile = ["uv", "sync"], "uv.lock"
                commands = {"test": ["uv", "run", "pytest", "-q"], "lint": ["uv", "run", "ruff", "check", "."]}
            elif (path / "requirements.txt").exists():
                install, lockfile = ["python", "-m", "pip", "install", "-r", "requirements.txt"], "requirements.txt"
                commands = {"test": ["python", "-m", "pytest", "-q"]}
            else:
                install = ["python", "-m", "pip", "install", "-e", "."]
                commands = {"test": ["python", "-m", "pytest", "-q"]}
            commands["build"] = ["python", "-m", "compileall", "-q", "."]

    if (path / "go.mod").exists() and not commands:
        stack.append("go")
        commands = {"build": ["go", "build", "./..."], "test": ["go", "test", "./..."], "lint": ["go", "vet", "./..."]}

    if (path / "pom.xml").exists() and not commands:
        stack.append("java-maven")
        commands = {"build": ["mvn", "-q", "-DskipTests", "package"], "test": ["mvn", "-q", "test"]}

    top_dirs = sorted(p.name for p in path.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name != "node_modules")
    conventions = [
        f for f in (".editorconfig", ".eslintrc", ".eslintrc.json", "eslint.config.js", ".prettierrc", "ruff.toml",
                    "Directory.Build.props", "AGENTS.md", ".github/copilot-instructions.md", "CONTRIBUTING.md",
                    ".specify/memory/constitution.md")
        if (path / f).exists()
    ]
    workflows = sorted(p.name for p in (path / ".github" / "workflows").glob("*.y*ml")) if (path / ".github" / "workflows").is_dir() else []

    return {
        "stack": stack or ["unknown"],
        "install": install,
        "lockfile": lockfile,
        "commands": commands,
        "top_level_dirs": top_dirs[:40],
        "convention_files": conventions,
        "ci_workflows": workflows,
        "spec_kit": detect_spec_kit(path),
    }


# Unfilled Spec Kit template placeholders look like [PROJECT_NAME] or [PRINCIPLE_1_NAME].
_PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9_]{2,}\]")


def detect_spec_kit(path: Path) -> dict[str, Any]:
    """Is the repo set up for Spec-Driven Development with GitHub Spec Kit (`specify init`)?"""
    constitution = path / ".specify" / "memory" / "constitution.md"
    try:
        text = constitution.read_text(encoding="utf-8") if constitution.is_file() else ""
    except OSError:
        text = ""
    commands = set()
    for folder, suffix in ((".github/agents", ".agent.md"), (".github/prompts", ".prompt.md")):
        for f in (path / folder).glob(f"speckit.*{suffix}"):
            commands.add(f.name[len("speckit."):-len(suffix)])
    return {
        "initialized": (path / ".specify").is_dir(),
        "constitution": bool(text.strip()) and not _PLACEHOLDER.search(text),
        "commands": sorted(commands),
        "agents_md": (path / "AGENTS.md").is_file(),
    }
