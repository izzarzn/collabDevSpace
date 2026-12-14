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
import tempfile
import threading
from pathlib import Path
from typing import Any

from .policy import HarnessError, mask_lines, mask_secrets

SAFE_BRANCH = re.compile(r"^[A-Za-z0-9._/\-]{1,200}$")
SAFE_SHA = re.compile(r"^[0-9a-f]{7,40}$")
PATCH_MAX_CHARS = 2_000_000
PATCH_MAX_LINE_CHARS = 4_000
# Lockfiles are excluded from captured patches (they are huge and generated).
LOCKFILE_EXCLUDES = [
    f":(exclude,glob){p}" for p in (
        "**/*.lock", "**/*-lock.json", "**/*-lock.yaml", "**/*.lock.json", "**/*.lockb", "**/npm-shrinkwrap.json",
        "**/go.sum",
    )
]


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


MAX_BRANCHES = 500


def list_branches(repo_url: str, token: str | None) -> dict[str, Any]:
    """Branch names of a remote repo (no clone), default branch first."""
    try:
        out = _git(["ls-remote", "--symref", repo_url, "HEAD", "refs/heads/*"], None, token, timeout=20)
    except HarnessError as e:
        raise HarnessError("Repository not found, or the server has no access to it.") from e
    default, names = None, set()
    for line in out.splitlines():
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            default = line[len("ref: refs/heads/"):-len("\tHEAD")]
            continue
        ref = line.split("\t", 1)[-1]
        name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ""
        if SAFE_BRANCH.match(name) and not name.startswith("-"):
            names.add(name)
    branches = sorted(names, key=str.lower)
    if default in names:
        branches.remove(default)
        branches.insert(0, default)
    return {"default": default if default in names else None, "branches": branches[:MAX_BRANCHES]}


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


def head_sha(workspace: Path) -> str | None:
    """The commit checked out in a workspace, or None when it is not a Git checkout."""
    if not (workspace / ".git").exists():
        return None
    try:
        return _git(["rev-parse", "HEAD"], workspace, None, timeout=30)
    except HarnessError:
        return None


def _check_rev(rev: str) -> str:
    if not (SAFE_SHA.match(rev) or SAFE_BRANCH.match(rev)) or rev.startswith("-") or ".." in rev:
        raise HarnessError(f"Invalid revision '{rev}'.")
    return rev


def capture_patch(workspace: Path, base: str, sha: str, secrets: list[str] | None = None,
                  max_chars: int = PATCH_MAX_CHARS, timeout: int = 120) -> str:
    """The change under test as a masked patch, without lockfiles or binary content, capped in size."""
    cmd = ["git", "-c", "core.quotepath=off", "diff", "--no-color", "--no-ext-diff",
           f"{_check_rev(base)}...{_check_rev(sha)}", "--", ".", *LOCKFILE_EXCLUDES]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, cwd=workspace, stdout=subprocess.PIPE, stderr=err, env=env)
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        try:
            lines = (raw.decode("utf-8", errors="replace") for raw in proc.stdout)
            patch, truncated = mask_lines(lines, secrets, max_line_chars=PATCH_MAX_LINE_CHARS, max_total_chars=max_chars)
            if truncated:
                proc.kill()
            proc.stdout.close()
            code = proc.wait()
        finally:
            timer.cancel()
        if code != 0 and not truncated:
            err.seek(0)
            message = err.read().decode("utf-8", errors="replace").strip()[-1500:]
            raise HarnessError(f"git diff failed: {mask_secrets(message, secrets)}")
    return patch


def capture_changed_files(workspace: Path, base: str, sha: str) -> list[dict[str, str]]:
    """[{status, path}] for every file changed between the base and the commit under test."""
    out = _git(["diff", "--name-status", "-z", f"{_check_rev(base)}...{_check_rev(sha)}"], workspace, None)
    tokens = [t for t in out.split("\0") if t]
    files: list[dict[str, str]] = []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        if status[:1] in ("R", "C") and i + 2 < len(tokens):
            files.append({"status": status[:1], "path": tokens[i + 2], "from": tokens[i + 1]})
            i += 3
        elif i + 1 < len(tokens):
            files.append({"status": status[:1], "path": tokens[i + 1]})
            i += 2
        else:
            break
    return files


# ------------------------------------------------------------------ profiling
LOCKFILES = {
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "package-lock.json": "npm",
}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError:
        return ""


def _python_quality(path: Path, commands: dict[str, list[str]]) -> dict[str, list[str]]:
    """Lint and typecheck commands for a Python repo, only when the repo configures the tool."""
    runner = ["uv", "run"] if (path / "uv.lock").exists() else ["python", "-m"]
    pyproject = _read_text(path / "pyproject.toml")
    setup_cfg = _read_text(path / "setup.cfg")
    found: dict[str, list[str]] = {}
    if "lint" not in commands and ((path / "ruff.toml").exists() or (path / ".ruff.toml").exists()
                                   or "[tool.ruff" in pyproject):
        found["lint"] = [*runner, "ruff", "check", "."]
    if (path / "mypy.ini").exists() or (path / ".mypy.ini").exists() or "[tool.mypy" in pyproject \
            or "[mypy" in setup_cfg:
        found["typecheck"] = [*runner, "mypy", "."]
    elif (path / "pyrightconfig.json").exists() or "[tool.pyright" in pyproject:
        found["typecheck"] = [*runner, "pyright"]
    return found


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
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pkg = {}
        scripts = pkg.get("scripts") or {}
        deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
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
        typecheck = next((s for s in ("typecheck", "type-check") if s in scripts), None)
        if typecheck:
            commands["typecheck"] = [pm, "run", typecheck]
        elif (path / "tsconfig.json").exists() and "typescript" in deps:
            commands["typecheck"] = ["npx", "--no", "tsc", "--noEmit"]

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
            commands.update(_python_quality(path, commands))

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
    # Newer Spec Kit versions install Copilot commands as skills: .github/skills/speckit-<cmd>/SKILL.md
    for f in (path / ".github" / "skills").glob("speckit-*/SKILL.md"):
        commands.add(f.parent.name[len("speckit-"):])
    return {
        "initialized": (path / ".specify").is_dir(),
        "constitution": bool(text.strip()) and not _PLACEHOLDER.search(text),
        "commands": sorted(commands),
        "agents_md": (path / "AGENTS.md").is_file(),
    }
