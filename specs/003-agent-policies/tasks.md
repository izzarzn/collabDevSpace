# Tasks: Agent Tool Policies and Budgets

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: Foundational

- [X] T001 Add `tools`, `tool_budget`, `speckit` per stage and `policies`, `sdd`, `agents` sections to `pipeline.yaml`
- [X] T002 Model and validate the policy sections in `harness/pipeline.py`

## Phase 2: User Story 1 - Allow-lists (P1)

- [X] T003 [US1] `guard_tool`, consecutive-error counter and escalation in `harness/workflow.py`
- [X] T004 [US1] Tests `test_tool_not_allowed_in_stage_is_blocked_and_logged`, `test_get_run_exposes_stage_policy`, `test_repeated_rejected_calls_escalate` in `tests/test_policies.py`

## Phase 3: User Story 2 - Budgets (P1)

- [X] T005 [US2] Per-stage metering, unmetered tools and `budget_warning` in `harness/workflow.py`
- [X] T006 [US2] Tests `test_tool_budget_escalates_and_resume_resets`, `test_other_members_do_not_use_the_owners_budget`, `test_new_stage_visit_gets_fresh_budget_but_keeps_total` in `tests/test_policies.py`; `test_wait_for_work_is_always_allowed_and_unmetered` in `tests/test_watch.py`

## Phase 4: User Story 3 - Agent file lint (P2)

- [X] T007 [US3] `check_agents` in `harness/agent_policy.py` and the `check-agents` command in `harness/cli.py`
- [X] T008 [US3] Tests `test_repo_agent_files_follow_policy`, `test_agent_lint_flags_extra_tools_and_unknown_servers` in `tests/test_policies.py`

## Phase 5: User Story 4 - Spec Kit requirement (P3)

- [X] T009 [US4] `detect_spec_kit` in `harness/repo.py`; `spec_kit` requirement, feature dir and analysis checks in `harness/workflow.py`
- [X] T010 [US4] Tests `test_repo_without_spec_kit_cannot_leave_repo_scan`, `test_spec_kit_switch_off_lets_repos_without_it_through`, `test_spec_must_live_in_feature_dir_without_open_clarifications`, `test_plan_needs_tasks_file_and_clean_analysis`, `test_detect_spec_kit`, `test_detect_spec_kit_commands_installed_as_skills` in `tests/test_policies.py`
