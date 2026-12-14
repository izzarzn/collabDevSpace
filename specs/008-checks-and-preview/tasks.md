# Tasks: Sandboxed Quality Checks and UI Preview

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: User Story 1 - Quality checks (P1)

- [X] T001 [US1] Executable allow-list, no-shell runner, env scrubbing and timeout in `harness/checks.py`
- [X] T002 [US1] Output digest, log masking, patch and test-result capture in `harness/checks.py` and `harness/repo.py`
- [X] T003 [US1] Tests `test_check_policies_reasons_and_step_events`, `test_command_allowlist_and_masking`, `test_digest_output_keeps_errors_and_tail`, `test_quality_config_changes`, `test_checks_run_on_pushed_commit` in `tests/test_api_and_checks.py`; `test_check_capture_masks_logs_excludes_lockfiles_and_keeps_workspace_clean` in `tests/test_projections.py`

## Phase 2: User Story 2 - UI preview (P2)

- [X] T004 [US2] Root discovery, SPA fallback, page list, `.buildroom/preview.json` mocks and storage shim in `harness/preview.py`
- [X] T005 [US2] Preview routes in `harness/api.py`
- [X] T006 [US2] Tests `test_angular_build_is_found_and_spa_routes_fall_back`, `test_static_apps_in_several_folders_are_all_listed` in `tests/test_preview.py`

## Phase 3: User Story 3 - Sandbox (P1)

- [X] T007 [US3] Sandbox headers, path checks, link expiry and head check in `harness/preview.py`
- [X] T008 [US3] Tests `test_refuses_traversal_dotfiles_and_missing_assets`, `test_not_available_without_passed_checks_or_after_commit_moves` in `tests/test_preview.py`
