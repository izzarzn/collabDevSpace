# Implementation Plan: Build Discussion and Suggestions

**Branch**: `005-discussion` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

Discussion items live in the run's data and are changed only through `Engine.post_discussion` and
`Engine.decide_suggestion`. An approved suggestion reuses the existing change-request path. The UI shows a
floating discussion window with an unread counter stored per build in `localStorage`.

## Technical Context

**Language/Version**: Python 3.12; TypeScript / React 18

**Primary Dependencies**: FastAPI, Pydantic 2; TanStack Query, `@ceridianhcm/components`

**Storage**: Run data (SQLite) and events; attachments under the run folder

**Testing**: pytest (`tests/test_discussion.py`); `npm run typecheck`

**Project Type**: Web application

**Constraints**: 500 items per build; 10 attachments of up to 5 MB

## Constitution Check

| Principle | Status |
|---|---|
| I. Harness owns the workflow | Pass: approvals go through change requests in `Engine` |
| II. Event-sourced | Pass: `discussion_posted`, `suggestion_decided` events |
| IV. Secure by default | Pass: owner checks, input limits, attachment validation and masking |
| V. Test-backed | Pass |

## Project Structure

```text
harness/
├── workflow.py        # post_discussion, decide_suggestion, add_attachment
└── api.py             # discussion and attachment routes
ui/src/
├── Discussion.tsx     # thread, suggestion decisions, Teams notifications
└── BuildDetail.tsx    # discussion window and unread counter
tests/
└── test_discussion.py
```

**Structure Decision**: Reuse the change-request flow instead of a separate replanning path.

## Complexity Tracking

None.
