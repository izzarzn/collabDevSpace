# Tasks: Triage Agent Follows Spec Kit

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

## Phase 1: User Story 1 - Triage checks feedback against the Spec Kit artifacts (P1)

- [X] T001 [US1] `RemediationRules.speckit` limited to `analyze`, and `remediation.speckit: [analyze]` in `harness/pipeline.py` and `pipeline.yaml` (AC-3)
- [X] T002 [US1] Triage `policy.speckit`, `next_step` and `context.triage.constitution`; `_spec_kit_gaps` includes triage commands in `harness/workflow.py` (AC-1, AC-2)
- [X] T003 [US1] Spec Kit section in `.github/agents/triage.agent.md`; triage exception in `.github/copilot-instructions.md`
- [X] T004 [US1] Tests `test_triage_follows_spec_kit_analyze`, `test_triage_without_spec_kit_gets_no_commands` in `tests/test_triage.py`; remediation `speckit` case in `test_pipeline_validates_remediation`

## Phase 2: User Story 2 - Only the triage agent decides the level (P1)

- [X] T005 [US2] Drop `auto_triage` and refuse the legacy key in `harness/pipeline.py`; remove it from `pipeline.yaml` (AC-4)
- [X] T006 [US2] Rename `harness/auto_triage.py` to `harness/triage_fallback.py` (`TriageFallback`, default levels only); wire it in `harness/api.py`; remove the owner routing endpoint (AC-5)
- [X] T007 [US2] Remove `auto_triage`, `auto_escalate_triage`, `owner_route_feedback` from `harness/workflow.py`; fix `harness/mcp_server.py` statuses; remove `TriageCard` and `api.routeFeedback` in `ui/src`; update `.github/agents/conductor.agent.md` (AC-4)
- [X] T008 [US2] Tests: `tests/test_auto_triage.py` â†’ `tests/test_triage_fallback.py`; remove owner routing tests in `tests/test_triage.py` and `tests/test_watch.py`; `tests/conftest.py`; docs in `docs/harness-policies.md` and `README.md`
