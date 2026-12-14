# Implementation Plan: Build Room MCP Tools

**Branch**: `002-mcp-tools` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

`harness/mcp_server.py` registers the Build Room tools on the MCP Python SDK server, mounted at `/mcp`
(streamable HTTP, stateless, JSON responses) by `harness/api.py`. Each tool wraps an `Engine` method in
the policy guard and converts `HarnessError` into `ToolError`.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**: MCP Python SDK ≥ 1.12, FastAPI

**Storage**: Via `Engine` (SQLite)

**Testing**: pytest with the FastAPI test client

**Project Type**: Web service

**Constraints**: Stateless transport; bounded response size; unmetered waits

## Constitution Check

| Principle | Status |
|---|---|
| I. Harness owns the workflow | Pass: tools only call `Engine` methods |
| III. Least privilege | Pass: guard runs before every tool |
| IV. Secure by default | Pass: agent-token auth, masked errors |
| V. Test-backed | Pass: `tests/test_api_and_checks.py`, `tests/test_watch.py`, `tests/test_policies.py` |

## Project Structure

```text
harness/
├── mcp_server.py        # tool registration, guards, error wrapping
├── api.py               # /mcp mount and auth middleware
└── policy.py            # token hashing and member lookup
tests/
├── test_api_and_checks.py
├── test_watch.py
└── test_policies.py
```

**Structure Decision**: Tools stay thin; behaviour lives in `harness/workflow.py`.

## Complexity Tracking

None.
