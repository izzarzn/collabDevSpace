# Feature Specification: Microsoft Teams Milestone Notifications

**Feature Branch**: `006-teams-integration` (retroactive; built on `feature/teams-integration`, merged
to `main` before Spec Kit adoption)

**Created**: 2026-12-14 (migrated from `specs/teams-integration/spec.md`)

**Status**: Partially implemented (P1 and P3 done; P2 deferred)

**Input**: "As a team building a feature with Build Room, I want short milestone cards in our Teams
channel, so that everyone knows when a build starts and when it is complete, while the discussion,
suggestions and approvals stay in the Build Room discussion window."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Start and completion cards (Priority: P1)

**Why this priority**: The team learns about new builds and raised pull requests without watching the
dashboard.

**Independent Test**: Start a build and record a PR with a mocked webhook; count the cards.

**Acceptance Scenarios**:

1. **Given** Teams is configured, **When** a build is started (`run_started`), **Then** one
   "Task started" card is posted with build id, builder, repository, branch and a link to the build.
2. **Given** a pull request is recorded (`pull_request_recorded`), **Then** one "Task completed" card is
   posted with the PR link and a link to the build.
3. **Given** a card was already sent for that build and kind, **Then** it is not sent again.

---

### User Story 2 - Revision and review cards (Priority: P2) — *Deferred*

From the original spec, not yet implemented:

1. When a later plan version reaches the plan gate, post "Plan revised (vN)" with the accepted suggestion
   and the task changes since the previous version.
2. Each review round posts "Review completed" first, then "Review revised (round N)", with the result,
   findings and the accepted suggestion if any.

Pick this up with `/speckit-specify` as a new feature when needed.

---

### User Story 3 - Teams failures never block a build (Priority: P1)

**Acceptance Scenarios**:

1. **Given** the webhook is down, **Then** the build keeps running; each card is tried at most 3 times
   (`teams_failed`, then `teams_gave_up`).
2. **Given** any failure, **Then** the webhook URL never appears in logs, events or errors.
3. **Given** `TEAMS_WEBHOOK_URL` is unset, **Then** the notifier is off.

### Edge Cases

- `TEAMS_WEBHOOK_URL` pasted as a Markdown link or with quotes is cleaned to the plain `https://` URL.
- On first enable the notifier starts from the latest event (no backfill of old builds); after a restart it
  resumes after the last Teams event.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Cards MUST be driven by the event log, so other features only use existing harness actions.
- **FR-002**: Each card kind MUST be sent at most once per build (idempotency key per build and kind).
- **FR-003**: Every card sent MUST be logged as `teams_notified` with `kind`, `title` and `subtitle`, so the
  discussion window can show the same notification.
- **FR-004**: Delivery MUST use the shared retry policy and the OS certificate store, with at most 3 attempts.
- **FR-005**: The webhook URL MUST be treated as a secret and masked everywhere.

### Key Entities

- **Card**: Adaptive Card with title, subtitle, facts and actions.
- **Teams event**: `teams_notified`, `teams_failed`, `teams_gave_up` with source event and attempt.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Exactly one start and one completion card per build in tests.
- **SC-002**: A Teams outage causes 0 failed or escalated builds.

## Assumptions

- A Teams Workflows "Send webhook alerts" URL is available; no Graph app registration is needed.
- Out of scope: discussion, suggestions or approvals inside Teams; a Teams channel per build.
