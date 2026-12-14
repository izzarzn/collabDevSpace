# Tasks: Dashboard, REST API and Live Views

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: Foundational

- [X] T001 FastAPI app, auth middleware and static UI mount in `harness/api.py`
- [X] T002 SQLite schema and migrations in `harness/store.py`; per-run files in `harness/run_store.py`

## Phase 2: User Story 1 - Sign in (P1)

- [X] T003 [US1] scrypt hashing, hashed tokens, roles and masking in `harness/policy.py`; login/sign-up/throttling routes in `harness/api.py`
- [X] T004 [US1] Tests `test_email_login_session_and_logout`, `test_login_rejects_bad_credentials_without_hinting`, `test_login_is_throttled_after_repeated_failures`, `test_sign_up_rejects_duplicates_and_weak_passwords`, `test_sign_up_domain_restriction`, `test_password_change_ends_sessions` in `tests/test_auth.py`

## Phase 3: User Story 2 - Start and follow builds (P1)

- [X] T005 [US2] Run routes and SSE streams in `harness/api.py` and `harness/broadcast.py`
- [X] T006 [P] [US2] Home composer and runs list in `ui/src/Home.tsx`
- [X] T007 [US2] Tests `test_event_stream_is_pushed_and_loses_nothing_for_a_slow_client`, `test_manifest_stream_sends_snapshot_then_latest_only_with_heartbeat`, `test_live_streams_are_capped_per_member` in `tests/test_api_and_checks.py`; `test_start_run_needs_one_target_and_distinct_repos`, `test_start_run_rejects_unsafe_inputs` in `tests/test_discussion.py`

## Phase 4: User Story 3 - Reports and evidence (P2)

- [X] T008 [US3] Projector lanes in `harness/projector.py`, rendering in `harness/views.py`, LLM client in `harness/llm.py`
- [X] T009 [P] [US3] Build page, stage panels and reports in `ui/src/BuildDetail.tsx`, `ui/src/Workflow.tsx`, `ui/src/StagePanels.tsx`, `ui/src/Report.tsx`
- [X] T010 [US3] Tests `test_parallel_capture_and_drain_flushes_summary_on_done`, `test_milestone_burst_coalesces_into_one_catch_up_synthesis`, `test_crash_gap_backfill_and_reproject`, `test_secrets_are_masked_in_events_and_files_are_private`, `test_api_views_artifacts_and_reproject` in `tests/test_projections.py`

## Phase 5: User Story 4 - Control the build (P2)

- [X] T011 [US4] Pause, resume, terminate and approval routes in `harness/api.py`; buttons and banners in `ui/src/BuildDetail.tsx`
- [X] T012 [US4] Tests `test_terminate_endpoint_checks_owner_token_and_input`, `test_pause_endpoints_check_owner_and_state` in `tests/test_watch.py`; `test_api_blocks_agent_style_approval_and_logs` in `tests/test_api_and_checks.py`
