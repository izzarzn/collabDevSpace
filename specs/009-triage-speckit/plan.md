# Implementation Plan: Triage Agent Follows Spec Kit

**Branch**: `SRK/Triage-Agent` | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

Triage gets its own Spec Kit command list, `remediation.speckit: [analyze]`, which `get_run` returns during triage
under the same rule as stage commands, together with the constitution path. The triage agent applies the `analyze`
rules read-only (no scripts, no hooks) and escalates constitution conflicts. The LLM router and the owner's
dashboard routing are removed, so the Copilot triage agent is the only decision-maker; the default-level timeout
moves to `harness/triage_fallback.py`.

## Technical Context

**Language/Version**: Python 3.12; TypeScript (React 18) for the dashboard

**Primary Dependencies**: Pydantic 2 (pipeline model), FastAPI, MCP Python SDK; no new dependencies

**Storage**: Unchanged (SQLite events; `routed_by` values `agent` and `harness` from now on)

**Testing**: pytest (`tests/test_triage.py`, `tests/test_policies.py`, `tests/test_triage_fallback.py`,
`tests/test_watch.py`); `npm run typecheck`

**Project Type**: Web service + dashboard

**Constraints**: Triage keeps its read-only tool set and its 12-call budget

## Constitution Check

| Principle | Status |
|---|---|
| I. Harness owns the workflow | Pass: routing still only through `route_feedback` and `_apply_routes`; agents never approve |
| II. Event-sourced | Pass: `feedback_routed` unchanged; old `auto`/`owner` events still render |
| III. Least privilege | Pass: triage gets one read-only Spec Kit command; no new tools. Size: see Complexity Tracking |
| IV. Secure by default | Pass: one less outbound LLM path; feedback text still never reaches a shell |
| V. Test-backed, simplicity | Pass: tests updated; module renamed, not a new abstraction |

## Project Structure

```text
harness/
├── pipeline.py          # RemediationRules.speckit, refuse remediation.auto_triage
├── workflow.py          # triage policy.speckit, constitution in context, remove auto/owner routing
├── triage_fallback.py   # was auto_triage.py: default-level timeout only
├── api.py               # fallback wiring, owner routing endpoint removed
└── mcp_server.py        # wait_for_work / wait_for_approval without auto triage
ui/src/                  # TriageCard and api.routeFeedback removed
.github/agents/          # triage.agent.md Spec Kit section, conductor.agent.md
pipeline.yaml, docs/harness-policies.md, .github/copilot-instructions.md
tests/
```

**Structure Decision**: Extend the existing `remediation` config and triage context instead of adding a stage.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|---|---|---|
| ~20 changed files (limit ~10) | Removing auto triage and owner routing touches config, engine, API, MCP, UI, agents, docs and tests | Two features would leave a half-removed router between them |
