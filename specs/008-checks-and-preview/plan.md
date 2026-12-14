# Implementation Plan: Sandboxed Quality Checks and UI Preview

**Branch**: `008-checks-and-preview` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

`harness/checks.py` runs the detected commands as argument lists from an executable allow-list, with a
scrubbed environment and a timeout, and stores masked logs, the patch and parsed test results as run
artifacts. `harness/preview.py` serves the built UI from the run workspace under `/preview/{token}/` with
a sandbox CSP and an injected shim for mocks and storage.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**: Standard library `subprocess`; FastAPI for preview routes

**Storage**: Run artifacts under `BUILDROOM_DATA_DIR/runs/`; in-memory preview links

**Testing**: pytest (`tests/test_api_and_checks.py`, `tests/test_preview.py`, `tests/test_projections.py`)

**Project Type**: Web service

**Constraints**: 900 s check timeout; 1 h link TTL; head checked every 5 s

## Constitution Check

| Principle | Status |
|---|---|
| IV. Secure by default | Pass: allow-list, no shell, env scrubbing, masking, sandbox CSP, path checks |
| II. Event-sourced | Pass: check steps recorded as events; logs as artifacts |
| V. Test-backed | Pass |

## Project Structure

```text
harness/
├── checks.py      # allow-list, run, digest, capture
├── repo.py        # patch and changed files
├── preview.py     # PreviewServer, root discovery, shim, headers
└── api.py         # preview routes
tests/
├── test_api_and_checks.py
├── test_preview.py
└── test_projections.py
```

**Structure Decision**: Checks run in the harness, not in agents, so evidence cannot be faked.

## Complexity Tracking

None.
