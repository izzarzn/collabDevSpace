# Tasks: Build Room MCP Tools

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: Foundational

- [X] T001 Mount the MCP server at `/mcp` with agent-token auth in `harness/api.py`
- [X] T002 Wrap `HarnessError` as `ToolError` in `harness/mcp_server.py`

## Phase 2: User Story 1 - Read run and next step (P1)

- [X] T003 [US1] `get_run` detail levels, `next_step`, `policy`, `budget_warning` in `harness/mcp_server.py` and `harness/workflow.py`
- [X] T004 [US1] Tests `test_mcp_get_run_detail_levels` in `tests/test_api_and_checks.py`; `test_agent_view_returns_only_what_the_stage_needs`, `test_response_size_is_counted_per_stage_with_budget_warning` in `tests/test_workflow.py`

## Phase 3: User Story 2 - Submit evidence (P1)

- [X] T005 [US2] Stage tools and idempotent `start_run` / `record_pull_request` in `harness/mcp_server.py`
- [X] T006 [US2] Tests `test_mcp_tools_and_start_run`, `test_mcp_blocks_tool_outside_its_stage` in `tests/test_api_and_checks.py`; `test_start_run_retry_with_client_key_returns_same_run` in `tests/test_workflow.py`; `test_pipeline_tool_names_match_mcp_server` in `tests/test_policies.py`

## Phase 4: User Story 3 - Waits (P2)

- [X] T007 [US3] Unmetered `wait_for_approval`, `wait_for_work`, `escalate` in `harness/mcp_server.py`
- [X] T008 [US3] Tests `test_returns_oldest_active_run_of_the_caller_only`, `test_times_out_without_work_and_is_bounded`, `test_wait_for_work_needs_an_agent_token`, `test_terminated_runs_are_never_picked_up` in `tests/test_watch.py`; `test_auth_separates_human_and_agent_tokens` in `tests/test_api_and_checks.py`
