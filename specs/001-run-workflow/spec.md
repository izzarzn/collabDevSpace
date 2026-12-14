# Feature Specification: Run Workflow Engine

**Feature Branch**: `001-run-workflow` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "Every feature build is a run that moves through fixed, policy-enforced stages with human
approval gates, so agents cannot skip steps or approve their own work."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run moves through the pipeline in order (Priority: P1)

A builder starts a run. Agents move it from `intake` to `done` through the stages in `pipeline.yaml`;
each stage can only be left when its required evidence exists.

**Why this priority**: The ordered, evidence-gated pipeline is the core product guarantee.

**Independent Test**: Drive a run from `intake` to `done` with synthetic evidence and approvals.

**Acceptance Scenarios**:

1. **Given** a run in `spec` without a submitted spec, **When** an agent calls `advance_stage`,
   **Then** the call is refused and the message names the missing requirement.
2. **Given** all requirements met, **When** `advance_stage` is called twice with the same `from_stage`,
   **Then** the run advances once (idempotent).
3. **Given** the next stage is a gate, **When** the run advances, **Then** status becomes
   `waiting_approval` and a pending approval is created.

---

### User Story 2 - Humans decide gates; rejections send work back (Priority: P1)

The run owner (with the stage permission) approves or rejects spec, plan, preview and release gates.

**Why this priority**: Human control is non-negotiable (Constitution I).

**Independent Test**: Approve and reject each gate as owner, non-owner and agent.

**Acceptance Scenarios**:

1. **Given** a pending gate, **When** an agent-token member decides it, **Then** it is refused and logged.
2. **Given** a pending gate, **When** the owner rejects it with a comment, **Then** the run returns to
   the gate's `on_reject` stage, later results are superseded and the comment is stored as feedback.
3. **Given** `gate_release`, **When** a member without `approve_release` decides, **Then** it is refused.

---

### User Story 3 - Failure loops are bounded and escalate (Priority: P2)

Failed checks, security rounds and reviews loop back, but never forever.

**Independent Test**: Fail checks/security more than the limit and confirm escalation, then resume.

**Acceptance Scenarios**:

1. **Given** quality checks failed `checks.max_retries` (3) times, **Then** the run is `escalated`.
2. **Given** new `critical`/`high` findings for `security.max_rounds` (3) rounds, **Then** the run escalates.
3. **Given** a failed review, **Then** the run returns to `build` with the findings as feedback.
4. **Given** an escalated run, **When** a human with `resume_run` resumes it, **Then** it continues.

---

### User Story 4 - Owner pauses, resumes, terminates or changes a build (Priority: P2)

**Acceptance Scenarios**:

1. **Given** an active or waiting run, **When** the owner pauses it, **Then** agents skip it until it is
   unpaused, and it returns to its previous status.
2. **Given** a non-finished run, **When** the owner terminates it, **Then** it is `cancelled` for good
   and agent tools stop working on it.
3. **Given** a change request, **Then** the run returns to `spec`, pending approvals are cancelled and the
   recorded pull request is kept.

### Edge Cases

- A completed run cannot be terminated; an escalated run can.
- Scope questions are limited to 2 rounds of 5 questions; after that assumptions are recorded.
- Spec with more than 5 ACs or plan with more than 8 tasks is rejected with a readable error.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST load stages, gates, `requires`, `on_reject`, limits and roles from `pipeline.yaml`
  and validate it at startup.
- **FR-002**: System MUST refuse `advance_stage` while any `requires` item is missing.
- **FR-003**: Only human members with the gate's permission MUST be able to decide approvals.
- **FR-004**: Rejections and change requests MUST supersede (not delete) results from the target stage onward.
- **FR-005**: Spec, plan, checks, security and review results MUST be versioned and append-only.
- **FR-006**: Checks and security loops MUST escalate after their configured limits.
- **FR-007**: The scope check MUST require `who`, `what`, `where`, `done` and enforce size limits
  (5 ACs, 8 tasks, 10 changed files).
- **FR-008**: The owner MUST be able to pause, unpause and terminate a run; termination is final.
- **FR-009**: Every state change MUST be recorded as an event.

### Key Entities

- **Run**: id, title, idea, repo, base branch, run branch, owner, status, current stage, data (spec, plan,
  checks, security, review, usage, feedback, change requests, pull request).
- **Approval**: run, gate stage, status (`pending`/`approved`/`rejected`/`cancelled`), decider, comment.
- **Event**: run, type, stage, actor, actor kind, payload, idempotency key, timestamp.
- **Stage**: id, agent, gate flag, permission, `on_reject`, `requires`, tools, tool budget, Spec Kit commands.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: No run reaches `done` without an approved spec, plan, preview and release gate.
- **SC-002**: No agent-token member can approve any gate (0 successful attempts in tests).
- **SC-003**: Every failure loop ends in success or escalation within its configured limit.

## Assumptions

- Agents run outside the harness (VS Code) and only reach it through MCP tools.
- One target repository per run; the run branch is created by the agents.
