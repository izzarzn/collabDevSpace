"""Optional Repository Knowledge Graph lookup for the repo_scan stage.

The harness starts the Knowledge Graph MCP server (`repo-kg-mcp`) over stdio on its own clone of the run's base
commit and asks it which files, symbols, dependencies, callers and tests relate to the idea. Graph results are
hints, never facts: every file and symbol is checked against the source at that commit before an agent sees it,
and the Repo Scout confirms what it actually read with save_feature_context. If the graph is off, unavailable or
stale, the caller gets a reason and the Repo Scout falls back to plain search.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Protocol

from .metrics import METRICS
from .scope import validate_repo_path

log = logging.getLogger("buildroom.graph")

MAX_FILES = 8           # files in a feature context
MAX_SYMBOLS = 6         # symbols kept per file
MAX_TESTS = 10
MAX_FOCUS = 3           # symbols expanded with dependencies and callers
MAX_LINKS = 6           # dependencies or callers kept per focus symbol
MAX_SIGNATURE = 140
MAX_FILE_BYTES = 2_000_000
MIN_VERIFIED_RATIO = 0.5
CODE_KINDS = ("function", "method", "class", "endpoint", "handler")
LINK_FIELDS = ("name", "kind", "file", "line")

Call = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class GraphStale(Exception):
    """The graph does not match the source at the run's base commit. The message is safe to show."""


class GraphError(Exception):
    """The graph server failed. The message is safe to show."""


class GraphClient(Protocol):
    def session(self, workspace: Path, db: Path) -> Any:
        """Async context manager yielding `call(tool, arguments) -> dict`."""


def idea_key(idea: str) -> str:
    return hashlib.sha256(" ".join(idea.lower().split()).encode()).hexdigest()[:24]


def root_cause(exc: BaseException) -> BaseException:
    """The MCP client runs in task groups, which wrap errors in exception groups: return the single real error."""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


def graph_db(cache_dir: Path, repo_url: str) -> Path:
    """One graph database per repo, shared by all runs; the graph indexes incrementally between commits."""
    return cache_dir / "kg" / f"{hashlib.sha256(repo_url.encode()).hexdigest()[:24]}.db"


def _child_env() -> dict[str, str]:
    """The MCP SDK adds only safe system variables; pass through uv/KG settings, never tokens or other secrets."""
    return {k: v for k, v in os.environ.items()
            if k.startswith("UV_") or k in ("SSL_CERT_FILE", "SSL_CERT_DIR")}


class StdioGraphClient:
    """Starts the Knowledge Graph MCP server for one lookup and talks to it over stdio."""

    def __init__(self, command: Sequence[str], log_file: Path | None = None):
        if not command:
            raise ValueError("command is required")
        self.command = list(command)
        self.log_file = log_file

    @asynccontextmanager
    async def session(self, workspace: Path, db: Path) -> AsyncIterator[Call]:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        db.parent.mkdir(parents=True, exist_ok=True)
        params = StdioServerParameters(
            command=self.command[0],
            # One refresh per session: the first call indexes the checkout, later calls reuse it.
            args=[*self.command[1:], "--repo", str(workspace), "--db", str(db), "--refresh-seconds", "3600"],
            env=_child_env())
        log_path = self.log_file or db.with_suffix(".log")
        with open(log_path, "a", encoding="utf-8") as errlog, METRICS.timed("graph.session"):
            async with stdio_client(params, errlog=errlog) as (read, write), ClientSession(read, write) as client:
                await client.initialize()

                async def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
                    result = await client.call_tool(tool, arguments)
                    text = "".join(getattr(c, "text", "") for c in result.content)
                    if getattr(result, "is_error", getattr(result, "isError", False)):
                        raise GraphError(f"{tool} failed: {text[:200]}")
                    try:
                        data = json.loads(text)
                    except ValueError as exc:
                        raise GraphError(f"{tool} returned invalid JSON") from exc
                    if not isinstance(data, dict):
                        raise GraphError(f"{tool} returned an unexpected result")
                    return data

                yield call


class SourceCheck:
    """Checks graph results against the files in the run's checkout (the source of truth)."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self._lines: dict[str, list[str] | None] = {}

    def path(self, rel: Any) -> str | None:
        """The normalized repo-relative path if it is safe and the file exists, else None."""
        if not isinstance(rel, str) or len(rel) > 300:
            return None
        try:
            rel = validate_repo_path(rel).removeprefix("./")
        except Exception:
            return None
        full = (self.root / rel).resolve()
        if not full.is_relative_to(self.root) or not full.is_file() or ".git" in Path(rel).parts:
            return None
        return rel

    def lines(self, rel: str) -> list[str] | None:
        if rel not in self._lines:
            full = self.root / rel
            try:
                ok = full.stat().st_size <= MAX_FILE_BYTES
                self._lines[rel] = full.read_text("utf-8", errors="replace").splitlines() if ok else None
            except OSError:
                self._lines[rel] = None
        return self._lines[rel]

    def located(self, item: dict[str, Any]) -> bool:
        """True when the item's file exists and its name appears at the start of its line range."""
        rel = self.path(item.get("file"))
        lines = self.lines(rel) if rel else None
        span = _span(item.get("lines")) or ((item["line"], item["line"]) if isinstance(item.get("line"), int) else None)
        if not lines or not span or not 1 <= span[0] <= len(lines):
            return False
        start, end = span
        window = "\n".join(lines[start - 1:max(start, min(end, start + 3))])
        anchor = _anchor(str(item.get("name", "")))
        return bool(anchor) and anchor in window


def _span(value: Any) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d+)-(\d+)", value) if isinstance(value, str) else None
    return (int(match[1]), int(match[2])) if match else None


def _anchor(name: str) -> str:
    """The most specific token of a symbol name, e.g. `#saveBtn` -> `saveBtn`, `GET /api/x` -> `/api/x`."""
    tokens = re.findall(r"/[\w/{}:.-]+|[A-Za-z_$][\w$]*", name.split("@")[0])
    return max(tokens, key=len) if tokens else ""


def _symbol(item: dict[str, Any]) -> dict[str, Any]:
    out = {k: item[k] for k in ("name", "kind", "lines") if item.get(k)}
    if item.get("signature"):
        out["signature"] = str(item["signature"])[:MAX_SIGNATURE]
    return out


def verify(raw: dict[str, Any], check: SourceCheck) -> tuple[dict[str, Any], dict[str, int]]:
    """Keep only files and symbols that exist at the checked-out commit. Returns (context, counts)."""
    counts = {"files_discovered": 0, "files_verified": 0, "symbols_discovered": 0, "symbols_verified": 0}
    files, endpoints = [], []
    for entry in [*raw.get("files", []), *raw.get("test_files", [])][: MAX_FILES * 2]:
        counts["files_discovered"] += 1
        rel = check.path(entry.get("file"))
        if not rel or any(f["file"] == rel for f in files):
            continue
        symbols = []
        for sym in entry.get("symbols", []):
            if sym.get("kind") == "file":
                continue
            counts["symbols_discovered"] += 1
            if check.located({**sym, "file": rel}):
                counts["symbols_verified"] += 1
                if len(symbols) < MAX_SYMBOLS:
                    symbols.append(_symbol(sym))
                if sym.get("kind") == "endpoint":
                    endpoints.append({"name": sym["name"], "file": rel, "lines": sym.get("lines")})
        counts["files_verified"] += 1
        if len(files) < MAX_FILES:
            files.append({"file": rel, "role": "test" if entry in raw.get("test_files", []) else "source",
                          "why": [str(w)[:160] for w in entry.get("why", [])[:2]], "symbols": symbols})
    tests = []
    for test in raw.get("tests", []):
        if len(tests) < MAX_TESTS and check.located(test):
            tests.append({k: test[k] for k in ("name", "file", "lines", "evidence") if test.get(k)})
    context = {"keywords": raw.get("keywords", [])[:10], "files": files, "endpoints": endpoints, "tests": tests}
    return {k: v for k, v in context.items() if v}, counts


def _links(items: list[dict[str, Any]], check: SourceCheck) -> list[dict[str, Any]]:
    """Dependencies or callers whose file exists; `line` is the call or reference site."""
    out = []
    for item in items:
        rel = check.path(item.get("file"))
        if rel and len(out) < MAX_LINKS:
            out.append({k: item[k] for k in LINK_FIELDS if item.get(k)} | {"file": rel})
    return out


async def retrieve(client: GraphClient, workspace: Path, db: Path, base_sha: str,
                   requirement: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Query the graph for `requirement` and verify the answer. Returns (candidate context, graph info).

    Raises GraphStale when the graph does not describe `base_sha`, GraphError when the server fails.
    """
    started = time.perf_counter()
    calls: dict[str, float] = {}
    check = SourceCheck(workspace)
    async with client.session(workspace, db) as call:

        async def timed(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
            t0 = time.perf_counter()
            try:
                return await call(tool, arguments)
            finally:
                ms = (time.perf_counter() - t0) * 1000
                METRICS.observe_ms(f"graph.mcp.{tool}", ms)
                calls[tool] = round(calls.get(tool, 0) + ms, 1)

        status = await timed("get_index_status", {})
        if not status.get("indexed"):
            raise GraphStale("the graph has no indexed files for this repo")
        indexed = str(status.get("last_indexed_commit") or "")
        if indexed != base_sha or status.get("up_to_date") is False:
            raise GraphStale(f"the graph is at commit {indexed[:7] or 'none'}, the run is at {base_sha[:7]}")
        raw = await timed("retrieve_feature_context", {"requirement": requirement[:4000], "limit": MAX_FILES})
        if "error" in raw:
            raise GraphError(f"retrieve_feature_context: {str(raw['error'])[:200]}")
        context, counts = verify(raw, check)
        if counts["symbols_discovered"] >= 2 and counts["symbols_verified"] < MIN_VERIFIED_RATIO * counts["symbols_discovered"]:
            raise GraphStale(f"only {counts['symbols_verified']} of {counts['symbols_discovered']} graph symbols "
                             "match the source")
        focus = [(s["name"], f["file"]) for f in context.get("files", []) if f["role"] == "source"
                 for s in f["symbols"] if s.get("kind") in CODE_KINDS][:MAX_FOCUS]
        links = []
        for name, file in focus:
            deps = await timed("get_dependencies", {"symbol": name, "file": file})
            found = await timed("get_callers", {"symbol": name, "file": file})
            link = {"symbol": name, "file": file,
                    "depends_on": _links(deps.get("items", []) if deps.get("found") else [], check),
                    "called_by": _links(found.get("callers", []) if found.get("found") else [], check)}
            if link["depends_on"] or link["called_by"]:
                links.append({k: v for k, v in link.items() if v})
    if links:
        context["links"] = links
    info = {"status": "ok", "indexed_commit": indexed, "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "calls": calls, **counts}
    return context, info
