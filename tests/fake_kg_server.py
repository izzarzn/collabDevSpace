"""A tiny stand-in for the Knowledge Graph MCP server (stdio), used by test_feature_context.py.

It answers for the repo built by that test: src/balance.py, src/ledger.py and tests/test_balance.py. Some answers
are deliberately wrong (a path outside the repo, a missing file, a symbol that is not in the source) so the tests
can check that Build Room verifies graph results against the source.
"""
from __future__ import annotations

import argparse
import json
import subprocess

from mcp.server.mcpserver import MCPServer

parser = argparse.ArgumentParser()
parser.add_argument("--mode", default="ok", choices=["ok", "stale", "error"])
parser.add_argument("--repo", required=True)
parser.add_argument("--db", required=True)
parser.add_argument("--refresh-seconds", default="2")
args = parser.parse_args()

server = MCPServer(name="fake-kg")


@server.tool()
def get_index_status() -> str:
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=args.repo, capture_output=True, text=True).stdout.strip()
    indexed = "0" * 40 if args.mode == "stale" else head
    return json.dumps({"indexed": True, "head_commit": head, "last_indexed_commit": indexed,
                       "up_to_date": indexed == head})


@server.tool()
def retrieve_feature_context(requirement: str, limit: int = 8) -> str:
    if args.mode == "error":
        raise RuntimeError("index is corrupt")
    return json.dumps({
        "requirement": requirement, "keywords": ["balance"],
        "files": [
            {"file": "src/balance.py", "score": 9.0, "why": ["name matches 'balance'"], "symbols": [
                {"name": "get_balance", "kind": "function", "file": "src/balance.py", "lines": "1-2",
                 "signature": "def get_balance(user):"},
                {"name": "ghost", "kind": "function", "file": "src/balance.py", "lines": "1-1"}]},
            {"file": "../outside.py", "score": 5.0, "symbols": []},
            {"file": "src/missing.py", "score": 4.0, "symbols": []},
        ],
        "test_files": [{"file": "tests/test_balance.py", "score": 3.0, "symbols": [
            {"name": "test_balance", "kind": "test", "file": "tests/test_balance.py", "lines": "1-2"}]}],
        "tests": [{"name": "test_balance", "kind": "test", "file": "tests/test_balance.py", "lines": "1-2",
                   "evidence": "direct"}],
    })


@server.tool()
def get_dependencies(symbol: str, file: str = "", depth: int = 1, reverse: bool = False) -> str:
    return json.dumps({"target": symbol, "found": True, "items": [
        {"name": "load_ledger", "kind": "function", "file": "src/ledger.py", "lines": "1-2", "depth": 1, "line": 2},
        {"name": "gone", "kind": "function", "file": "src/gone.py", "lines": "1-1", "depth": 1, "line": 3}]})


@server.tool()
def get_callers(symbol: str, file: str = "", depth: int = 1) -> str:
    return json.dumps({"symbol": symbol, "found": True, "callers": [
        {"name": "test_balance", "kind": "test", "file": "tests/test_balance.py", "lines": "1-2", "depth": 1,
         "line": 2}]})


if __name__ == "__main__":
    server.run("stdio")
