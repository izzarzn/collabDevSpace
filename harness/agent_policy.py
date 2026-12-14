"""Least-privilege check of the Copilot agent files against pipeline.yaml `agents`.

Each agent may only ask for the built-in tools and MCP servers listed for it, every agent must use the
Build Room MCP server, and every MCP server named in the policy must exist in .vscode/mcp.json.

    buildroom check-agents
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from .pipeline import Pipeline

_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*(\n|$)", re.S)


def read_frontmatter_tools(path: Path) -> list[str]:
    match = _FRONTMATTER.match(path.read_text(encoding="utf-8-sig"))
    meta = (yaml.safe_load(match.group(1)) if match else None) or {}
    return [str(t) for t in meta.get("tools") or []]


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments (outside strings) and trailing commas, as VS Code allows in mcp.json."""
    out, i, in_str = [], 0, False
    while i < len(text):
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            i = text.find("\n", i)
            if i < 0:
                break
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def mcp_servers(mcp_json: Path) -> set[str] | None:
    if not mcp_json.is_file():
        return None
    return set(json.loads(_strip_jsonc(mcp_json.read_text(encoding="utf-8"))).get("servers", {}))


def check_agents(pipeline: Pipeline, agents_dir: Path, mcp_json: Path) -> list[str]:
    """Return a list of policy violations (empty when every agent file follows the policy)."""
    problems: list[str] = []
    servers = mcp_servers(mcp_json)
    if servers is not None:
        for server in sorted({s for p in pipeline.agents.values() for s in p.mcp} - servers):
            problems.append(f"pipeline.yaml: MCP server '{server}' is not defined in {mcp_json.name}")
    for name, allowed in pipeline.agents.items():
        path = agents_dir / f"{name}.agent.md"
        if not path.is_file():
            problems.append(f"{name}: agent file {path.name} not found")
            continue
        tools = read_frontmatter_tools(path)
        if not any(t.startswith("buildroom/") for t in tools):
            problems.append(f"{name}: must use the Build Room MCP server ('buildroom/*')")
        for tool in tools:
            server, is_mcp, _ = tool.partition("/")
            if is_mcp and server not in allowed.mcp:
                problems.append(f"{name}: MCP server '{server}' is not allowed (pipeline.yaml agents.{name}.mcp)")
            elif not is_mcp and tool not in allowed.tools:
                problems.append(f"{name}: tool '{tool}' is not allowed (pipeline.yaml agents.{name}.tools)")
    return problems
