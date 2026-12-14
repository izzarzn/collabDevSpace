# Tasks: Repo Scan and Feature Context

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: User Story 1 - Scan the repo (P1)

- [X] T001 [US1] Workspace sync, profile and command detection, Spec Kit detection in `harness/repo.py`
- [X] T002 [US1] Tests `test_detect_profile_node`, `test_detect_profile_typecheck` in `tests/test_api_and_checks.py`; `test_detect_spec_kit` in `tests/test_policies.py`

## Phase 2: User Story 2 - Verified graph context (P2)

- [X] T003 [US2] Stdio graph client, retrieval, verification and caps in `harness/graph_context.py`
- [X] T004 [P] [US2] Atomic JSON cache in `harness/cache.py`
- [X] T005 [US2] `retrieve_feature_context` / `save_feature_context` in `harness/workflow.py` and `harness/mcp_server.py`
- [X] T006 [US2] Fake graph server in `tests/fake_kg_server.py`
- [X] T007 [US2] Tests `test_verify_keeps_only_files_and_symbols_that_exist_in_the_source`, `test_retrieve_treats_a_graph_at_another_commit_as_stale`, `test_retrieve_treats_mostly_wrong_symbols_as_stale`, `test_graph_context_is_verified_confirmed_and_served_to_later_stages`, `test_save_feature_context_only_accepts_files_in_the_scanned_repo` in `tests/test_feature_context.py`

## Phase 3: User Story 3 - Without a graph (P1)

- [X] T008 [US3] Fallback statuses in `harness/mcp_server.py`; reuse-rate metric in `harness/workflow.py`; command parsing in `harness/config.py`
- [X] T009 [US3] Tests `test_without_a_usable_graph_the_scout_falls_back_to_search`, `test_stages_without_a_feature_context_count_against_the_reuse_rate`, `test_kg_command_accepts_a_json_array_or_a_shell_string` in `tests/test_feature_context.py`
