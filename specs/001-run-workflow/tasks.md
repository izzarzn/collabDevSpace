# Tasks: Run Workflow Engine

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: Foundational

- [X] T001 Define stages, gates, `requires`, `on_reject`, limits and roles in `pipeline.yaml`
- [X] T002 Load and validate the pipeline with Pydantic models in `harness/pipeline.py`
- [X] T003 SQLite tables `runs`, `approvals`, `events` in `harness/store.py`

## Phase 2: User Story 1 - Ordered pipeline (P1)

- [X] T004 [US1] `start_run`, `advance_stage` with requirement checks and idempotency in `harness/workflow.py`
- [X] T005 [US1] Tests `test_happy_path_reaches_done`, `test_cannot_skip_requirements`, `test_advance_is_idempotent` in `tests/test_workflow.py`

## Phase 3: User Story 2 - Human gates (P1)

- [X] T006 [US2] Approval decisions with role/owner checks, `on_reject` and result invalidation in `harness/workflow.py`
- [X] T007 [US2] Tests `test_only_the_owner_with_the_right_role_can_decide_and_blocks_are_logged`, `test_release_gate_needs_release_permission`, `test_reject_sends_back_with_feedback` in `tests/test_workflow.py`; `test_rejected_gate_returns_the_run_at_the_earlier_stage` in `tests/test_watch.py`

## Phase 4: User Story 3 - Bounded failure loops (P2)

- [X] T008 [US3] Check retries, security rounds, review failure and escalate/resume in `harness/workflow.py`
- [X] T009 [US3] Scope checklist and size limits in `harness/scope.py`
- [X] T010 [US3] Tests `test_failed_checks_escalate_after_retry_limit_and_resume`, `test_security_rounds_escalate_and_scanner_errors_escalate`, `test_failed_review_sends_back_to_build`, `test_scope_questions_then_assumptions`, `test_spec_and_plan_size_limits` in `tests/test_workflow.py`

## Phase 5: User Story 4 - Pause, terminate, change requests (P2)

- [X] T011 [US4] Pause/unpause, terminate and change requests in `harness/workflow.py`
- [X] T012 [US4] Tests `test_owner_terminates_a_run_and_it_is_final`, `test_change_request_goes_back_to_spec_and_keeps_pr` in `tests/test_workflow.py`; `test_paused_runs_are_skipped_until_resumed_with_their_previous_status` in `tests/test_watch.py`
