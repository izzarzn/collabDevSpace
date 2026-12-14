# Feature Specification: Dashboard, REST API and Live Views

**Feature Branch**: `004-dashboard-api-ui` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "Humans sign in to a web dashboard to start builds, follow them live, read reports and evidence,
and approve, pause, resume or terminate them."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Sign in securely (Priority: P1)

**Why this priority**: Every other action depends on an authenticated member with a role.

**Independent Test**: Sign up, sign in, sign out; fail logins until throttled.

**Acceptance Scenarios**:

1. **Given** a new email in an allowed domain and a password of 12+ characters, **When** the user signs up,
   **Then** an account with the sign-up role is created and they can sign in.
2. **Given** wrong credentials, **Then** login fails without hinting which part was wrong.
3. **Given** repeated failed logins, **Then** further attempts get `429` with `Retry-After`.
4. **Given** a password change, **Then** existing sessions end.

---

### User Story 2 - Start a build and follow it live (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a title, idea, 1–6 distinct HTTPS repos with exactly one target, up to 5 Jira keys and
   10 links, **When** the builder starts a build, **Then** a run is created and shown on Home.
2. **Given** an open build page, **When** events happen, **Then** the page updates through SSE without reload.
3. **Given** more than the allowed open streams for one member, **Then** the next stream gets `429`.
4. **Given** a slow client, **Then** no event is lost on the global stream.

---

### User Story 3 - Read reports and evidence (Priority: P2)

The build page shows the workflow steps, stage panels, activity log and evidence (stakeholder summary,
developer report, artifacts, attachments) with Markdown/PDF export.

**Acceptance Scenarios**:

1. **Given** events for a run, **Then** `ui_manifest.json`, `dev_report.md` and `stakeholder_summary.md`
   are projected from the event log and can be rebuilt with `reproject`.
2. **Given** no LLM endpoint, **Then** the stakeholder summary is skipped and the rest still works.
3. **Given** a burst of milestone events, **Then** they coalesce into one summary synthesis.

---

### User Story 4 - Control the build (Priority: P2)

**Acceptance Scenarios**:

1. **Given** the owner, **Then** "Pause build" / "Resume" and "Terminate build" are shown; others do not see them.
2. **Given** an escalated run, **When** a member with `resume_run` clicks "Resume build", **Then** it continues.
3. **Given** a pending gate, **When** the owner approves or rejects with a comment, **Then** the decision is recorded.

### Edge Cases

- Unsafe inputs (non-HTTPS URLs, duplicate repos, bad path segments) are rejected with `400`.
- A corrupt trailing JSONL line is ignored; crash gaps are backfilled at startup.
- Secrets are masked in events and run files; run files are private (`0700`/`0600`).

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Passwords MUST be hashed with scrypt; session and agent tokens MUST be stored hashed.
- **FR-002**: Login and sign-up MUST be throttled; sessions MUST expire after 12 hours.
- **FR-003**: Every `/api` route except health, login, sign-up and options MUST require a session.
- **FR-004**: Actions MUST check role permissions and owner-only rules on the server.
- **FR-005**: Views MUST be rebuildable from the event log alone.
- **FR-006**: SSE streams MUST be capped per member and send heartbeats.
- **FR-007**: The UI MUST use Everest components (`@ceridianhcm/components`).

### Key Entities

- **Member**: name, email, role, password hash, agent token hash.
- **Session**: token hash, member, expiry.
- **View**: `ui_manifest.json`, `dev_report.md`, `stakeholder_summary.md` per run.
- **Artifact**: patches, check logs, test results, security reports per run.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A builder can start a build and see its first update without reloading the page.
- **SC-002**: Deleting a run's views and calling `reproject` reproduces identical views.
- **SC-003**: No plaintext password or token is stored.

## Assumptions

- TLS is terminated by a reverse proxy in production.
- The LLM endpoint is optional.
