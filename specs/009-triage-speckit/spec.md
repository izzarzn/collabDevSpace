# Feature Specification: Triage Agent Follows Spec Kit

**Feature Branch**: `SRK/Triage-Agent`

**Created**: 2026-12-14

**Status**: Draft

**Input**: User description: "Make the new triage agent follow the Spec Kit that the other agents follow. The level
for each feedback item must be decided by the Copilot triage agent: remove the server-side LLM auto triage and the
owner's manual routing from the dashboard. Keep the timeout fallback and the triage on/off switch."

## Clarifications

### Session 2026-12-14

- Q: What does triage do with feedback that conflicts with the target repo's constitution? → A: Escalate to a human
  (constitution changes are outside a run, as in `/speckit.analyze`).
- Q: Should the server-side auto triage follow the same rules? → A: No, remove auto triage; the Copilot triage
  agent decides the level.
- Q: Keep the timeout fallback that gives waiting feedback its default level? → A: Yes.
- Q: Keep the owner's manual routing from the dashboard? → A: No, only the triage agent routes.
- Q: Keep the `remediation.triage` on/off switch? → A: Yes.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Triage checks feedback against the Spec Kit artifacts (Priority: P1)

When someone rejects a gate, requests a change, approves a suggestion or the AI review fails, the triage agent
classifies each feedback item against the target repo's constitution and the run's `spec.md`, `plan.md` and
`tasks.md`, applying the `/speckit.analyze` rules read-only, and routes it to scope, tasks or code.

**Why this priority**: Without it, feedback can send the build back to the wrong stage or ask for something the
constitution forbids, and the error is only caught later by `/speckit.analyze` or the reviewer.

**Independent Test**: Put a run whose repo has Spec Kit into triage and call `get_run` as the triage agent.

**Acceptance Scenarios**:

1. **AC-1**: **Given** a run in triage whose repo has Spec Kit, **When** the triage agent calls `get_run`,
   **Then** `policy.speckit` is `["analyze"]`, `next_step` names `/speckit.analyze`, and `context.triage` gives
   the constitution path and the feature folder.
2. **AC-2**: **Given** a run in triage whose repo has no Spec Kit and Spec Kit is not required, **When** the triage
   agent calls `get_run`, **Then** `policy.speckit` is empty and no constitution path is given.
3. **AC-3**: **Given** a pipeline whose `remediation.speckit` lists a command other than `analyze`, **When** the
   pipeline is loaded, **Then** it is refused.

---

### User Story 2 - Only the triage agent decides the level (Priority: P1)

The harness no longer routes feedback with an LLM, and the owner can no longer route it from the dashboard. The
Conductor always delegates a run in triage to the triage agent.

**Why this priority**: One decision-maker that follows the Spec Kit rules gives consistent, auditable routing.

**Independent Test**: Load a pipeline with `remediation.auto_triage`, and call the old owner routing endpoint.

**Acceptance Scenarios**:

1. **AC-4**: **Given** a pipeline that still sets `remediation.auto_triage`, **When** it is loaded, **Then** it is
   refused with a message that the triage agent routes feedback; **and** a run in triage always reports
   `current_agent: triage`.
2. **AC-5**: **Given** feedback waiting in triage longer than `remediation.fallback_seconds`, **When** the
   fallback sweep runs, **Then** every item takes its default level (`routed_by: harness`), and escalated or
   paused runs are never routed.

### Edge Cases

- A triage that escalates (constitution conflict, budget, unsafe request) is resumed by a human and goes back to
  the triage agent with a fresh budget.
- Spec Kit is required but the repo lacks `analyze`: the run cannot leave `repo_scan` (existing `spec_kit` check).
- Old runs with `routed_by: auto` or `owner` events still display correctly.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `pipeline.yaml` MUST accept `remediation.speckit`, limited to read-only commands (`analyze`).
- **FR-002**: `get_run` in triage MUST return `remediation.speckit` in `policy.speckit` under the same rule as
  stages (Spec Kit required, or the repo has it), and the constitution path in `context.triage` when it does.
- **FR-003**: The triage agent MUST apply the `analyze` rules without running scripts or hooks, escalate items
  that conflict with the constitution, and name the affected artifact in each route's reason.
- **FR-004**: The harness MUST NOT route feedback with an LLM; `remediation.auto_triage` MUST be refused.
- **FR-005**: The owner routing endpoint and dashboard card MUST be removed.
- **FR-006**: The `fallback_seconds` default-level routing and the `remediation.triage` switch MUST keep working.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of agent-routed feedback in Spec Kit repos is decided by the triage agent with `analyze` in its
  policy.
- **SC-002**: No code path routes feedback except the triage agent, the default-level fallback and the
  `triage: false` switch.
- **SC-003**: `uv run pytest -q`, `uv run buildroom check-agents` and `npm run typecheck` pass.

## Assumptions

- The triage agent keeps its read-only tool set (no edit, no terminal); `analyze` is the only Spec Kit command that
  fits it.
- `BUILDROOM_LLM_URL` stays for report generation.
- Out of scope: running `/speckit.converge` in triage; changing the routing levels.
