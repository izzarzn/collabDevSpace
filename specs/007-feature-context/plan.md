# Implementation Plan: Repo Scan and Feature Context

**Branch**: `007-feature-context` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

`harness/repo.py` syncs the git workspace and detects the repo profile. `harness/graph_context.py` starts
the knowledge graph MCP server over stdio, queries it, verifies every file and symbol against the source
and caps the result. `harness/cache.py` stores confirmed contexts as atomic JSON files.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**: MCP Python SDK (stdio client), git CLI

**Storage**: Workspaces and `cache/feature_context/` under `BUILDROOM_DATA_DIR`

**Testing**: pytest with `tests/fake_kg_server.py`

**Project Type**: Web service

**Constraints**: `BUILDROOM_KG_TIMEOUT` (default 120 s) per lookup; caps 8 files / 6 symbols / 10 tests

## Constitution Check

| Principle | Status |
|---|---|
| III. Least privilege | Pass: small capped context; scrubbed env for the graph process |
| IV. Secure by default | Pass: path checks; token not exposed; optional integration |
| V. Test-backed | Pass |

## Project Structure

```text
harness/
├── repo.py            # sync_workspace, profile and command detection, detect_spec_kit
├── graph_context.py   # StdioGraphClient, retrieve, verify, caps
└── cache.py           # JsonCache
tests/
├── test_feature_context.py
├── fake_kg_server.py
└── test_api_and_checks.py   # profile detection
```

**Structure Decision**: Graph access behind a small client interface so tests use a fake server.

## Complexity Tracking

None.
