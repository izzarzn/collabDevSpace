# Implementation Plan: Run Workflow Engine

**Branch**: `001-run-workflow` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

A single `Engine` class owns the run lifecycle. Stage order, gates, requirements and limits come from
`pipeline.yaml` (validated with Pydantic). State is stored in SQLite and every change is an event.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**: Pydantic 2, PyYAML

**Storage**: SQLite (`runs`, `approvals`, `events`) plus per-run JSONL mirror

**Testing**: pytest (in-process engine, temporary data dir)

**Target Platform**: Linux container / Windows dev machine

**Project Type**: Web service (harness)

**Constraints**: Deterministic transitions; no stage skipping; idempotent `advance_stage`

**Scale/Scope**: Tens of concurrent runs per team

## Constitution Check

| Principle | Status |
|---|---|
| I. Harness owns the workflow | Pass: all transitions in `Engine`; agents refused at gates |
| II. Event-sourced | Pass: every transition logs an event; results versioned |
| III. Least privilege | Pass: limits from `pipeline.yaml` |
| IV. Secure by default | Pass: permission checks per action |
| V. Test-backed | Pass: `tests/test_workflow.py`, `tests/test_watch.py` |

## Project Structure

### Documentation (this feature)

```text
specs/001-run-workflow/
├── spec.md
├── plan.md
└── tasks.md
```

### Source Code (repository root)

```text
pipeline.yaml            # stages, gates, requires, on_reject, limits, roles
harness/
├── pipeline.py          # Pydantic models and loader for pipeline.yaml
├── workflow.py          # Engine: lifecycle, gates, invalidation, escalation, pause/terminate
├── scope.py             # scope checklist, spec/plan size validation
└── store.py             # SQLite tables runs, approvals, events
tests/
├── test_workflow.py
└── test_watch.py
```

**Structure Decision**: Single Python package `harness/`; tests in `tests/`.

## Complexity Tracking

None.
