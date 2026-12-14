# Implementation Plan: Dashboard, REST API and Live Views

**Branch**: `004-dashboard-api-ui` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

FastAPI serves the REST and SSE API under `/api` and the built dashboard at `/`. A projector turns events
into views in two lanes: a fast deterministic lane (`ui_manifest.json`, `dev_report.md`) and an async
synthesis lane (`stakeholder_summary.md` through an optional OpenAI-compatible LLM). The React dashboard
reads the API with TanStack Query and listens to SSE.

## Technical Context

**Language/Version**: Python 3.12; TypeScript ~5.6 / React 18

**Primary Dependencies**: FastAPI, Uvicorn, Pydantic 2, httpx, truststore; Vite, React Router, TanStack
Query, `@ceridianhcm/components`, react-markdown, pdfmake

**Storage**: SQLite (`members`, `sessions`, `runs`, `approvals`, `events`); per-run `raw/`, `views/`,
`artifacts/` under `BUILDROOM_DATA_DIR`

**Testing**: pytest (API, auth, projections); `npm run typecheck` for the UI

**Target Platform**: Docker (non-root) or local `uv run buildroom serve`

**Project Type**: Web application (backend + frontend)

**Constraints**: Views rebuildable from events; bounded SSE streams per member

## Constitution Check

| Principle | Status |
|---|---|
| II. Event-sourced | Pass: views projected from events; `reproject` |
| IV. Secure by default | Pass: scrypt, hashed tokens, throttling, input validation, masking |
| V. Test-backed | Pass: `tests/test_auth.py`, `tests/test_api_and_checks.py`, `tests/test_projections.py` |

## Project Structure

```text
harness/
├── api.py            # routes, auth middleware, SSE, static UI mount
├── policy.py         # members, roles, password/token hashing, masking
├── store.py          # SQLite
├── run_store.py      # per-run files and path validation
├── projector.py      # fast and synthesis lanes
├── views.py          # manifest and report rendering
├── broadcast.py      # SSE pub/sub
├── llm.py            # optional LLM client
└── metrics.py        # counters and timers
ui/src/
├── Home.tsx, BuildDetail.tsx, Workflow.tsx, StagePanels.tsx, Report.tsx
├── api.ts, hooks.ts, types.ts, events.ts, components.tsx
tests/
├── test_auth.py
├── test_api_and_checks.py
└── test_projections.py
```

**Structure Decision**: Backend in `harness/`, frontend in `ui/` built to `ui/dist`.

## Complexity Tracking

None.
