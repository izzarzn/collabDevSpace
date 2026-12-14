# Tasks: Microsoft Teams Milestone Notifications

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: P1 and P3 implemented before Spec Kit adoption; P2 deferred.

## Phase 1: Foundational

- [X] T001 Webhook client with the shared retry policy and the OS certificate store in `harness/teams.py`
- [X] T002 Settings `TEAMS_WEBHOOK_URL`, `TEAMS_POLL_SECONDS`, `TEAMS_CHANNEL_URL`, URL cleaning and masking in `harness/config.py`

## Phase 2: User Story 1 - Start and completion cards (P1)

- [X] T003 [US1] Event-log notifier with "Task started" and "Task completed" cards, sent once each, in `harness/teams.py`
- [X] T004 [US1] Test `test_task_started_on_new_build_and_task_completed_on_pull_request` in `tests/test_teams.py`

## Phase 3: User Story 3 - Non-blocking failures (P1)

- [X] T005 [US3] Retries across ticks with `teams_failed` / `teams_gave_up` in `harness/teams.py`
- [X] T006 [US3] Tests `test_outage_is_retried_then_given_up_without_blocking_or_leaking_the_url`, `test_webhook_url_is_cleaned_masked_and_turns_the_notifier_on` in `tests/test_teams.py`

## Phase 4: User Story 2 - Revision and review cards (P2, deferred)

- [ ] T007 [US2] "Plan revised (vN)" card on later plan versions at `gate_plan` in `harness/teams.py`
- [ ] T008 [US2] "Review completed" / "Review revised (round N)" cards on `review_passed` / `review_failed` in `harness/teams.py`
- [ ] T009 [US2] Tests for both cards in `tests/test_teams.py`
