# Tasks: Build Discussion and Suggestions

**Input**: [spec.md](./spec.md), [plan.md](./plan.md)

**Status**: All tasks implemented before Spec Kit adoption; recorded retroactively.

## Phase 1: User Story 1 - Comment and suggest (P1)

- [X] T001 [US1] `post_discussion` with kind, length, owner and item-limit rules in `harness/workflow.py`
- [X] T002 [US1] Discussion route in `harness/api.py`
- [X] T003 [US1] Test `test_owner_can_comment_but_not_suggest` in `tests/test_discussion.py`

## Phase 2: User Story 2 - Owner decisions (P1)

- [X] T004 [US2] `decide_suggestion` with note rule and change request on approval in `harness/workflow.py`
- [X] T005 [US2] Tests `test_only_the_owner_decides_and_approval_rebuilds_the_plan`, `test_agents_cannot_decide_suggestions` in `tests/test_discussion.py`

## Phase 3: User Story 3 - Discussion window (P2)

- [X] T006 [P] [US3] Thread, decisions and Teams notifications in `ui/src/Discussion.tsx`
- [X] T007 [P] [US3] Discussion window, Teams link and unread counter in `ui/src/BuildDetail.tsx`
- [X] T008 [US3] Test `test_settings_expose_teams_channel` in `tests/test_discussion.py`

## Phase 4: User Story 4 - Attachments (P3)

- [X] T009 [US4] Owner-only attachments with type, size, count checks and masking in `harness/workflow.py` and `harness/run_store.py`
- [X] T010 [US4] Test `test_attachments_are_validated_masked_and_owner_only` in `tests/test_discussion.py`
