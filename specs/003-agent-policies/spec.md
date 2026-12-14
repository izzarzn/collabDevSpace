# Feature Specification: Agent Tool Policies and Budgets

**Feature Branch**: `003-agent-policies` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "Each agent may only use the tools its stage allows, within a budget, and a run escalates when
an agent loops or keeps calling the wrong tools. Agent files are checked against the same policy."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Calls outside the stage allow-list are blocked (Priority: P1)

**Why this priority**: Least privilege per stage (Constitution III).

**Independent Test**: Call a tool not listed for the current stage and check the block and the event.

**Acceptance Scenarios**:

1. **Given** a run in `scope`, **When** an agent calls `run_quality_checks`, **Then** the call is refused,
   an `action_blocked` event is logged and the allowed tools are returned.
2. **Given** 3 rejected calls in a row (`max_consecutive_errors`), **Then** the run escalates.
3. **Given** a successful call after rejections, **Then** the error counter resets.

---

### User Story 2 - Stage tool budgets stop runaway agents (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a stage budget (default 25, per-stage override), **When** the owner's agent exceeds it,
   **Then** the run escalates with `budget_exceeded` and the call does not run.
2. **Given** 80% of the budget used (`budget_warning_ratio`), **Then** responses include `budget_warning`.
3. **Given** a new visit to a stage, **Then** the per-stage count resets but the total is kept.
4. **Given** another member's calls on the run, **Then** they do not use the owner's budget.
5. **Given** `escalate`, `wait_for_approval` or `wait_for_work`, **Then** the call is not metered.

---

### User Story 3 - Agent files follow the policy (Priority: P2)

`uv run buildroom check-agents` validates `.github/agents/*.agent.md` against `agents:` in `pipeline.yaml`.

**Acceptance Scenarios**:

1. **Given** an agent file that declares a built-in tool not allowed for that agent, **Then** a violation
   is reported.
2. **Given** an agent that uses an MCP server not listed for it or missing from `.vscode/mcp.json`,
   **Then** a violation is reported.
3. **Given** the repo's own agent files, **Then** no violations are reported.

---

### User Story 4 - Spec Kit requirement in target repos (Priority: P3)

**Acceptance Scenarios**:

1. **Given** `sdd.require_spec_kit` on and a repo without `.specify`, **Then** the run cannot leave `repo_scan`.
2. **Given** the switch off, **Then** repos without Spec Kit pass and repos with it still use it.
3. **Given** a spec outside `specs/<run-id>` or with open clarifications, **Then** `submit_spec` is refused.
4. **Given** a plan without `tasks.md` or with CRITICAL `/speckit.analyze` findings, **Then** `submit_plan`
   is refused.

### Edge Cases

- Always-allowed tools: `start_run`, `get_run`, `list_runs`, `advance_stage`, `log_progress`,
  `escalate`, `wait_for_approval`, `wait_for_work`.
- Blocked calls do not use budget but do count toward the consecutive-error limit.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Each stage MUST define its allowed tools and optional budget in `pipeline.yaml`.
- **FR-002**: The guard MUST block disallowed calls, log them and return the allowed list.
- **FR-003**: Exceeding the stage budget or the consecutive-error limit MUST escalate the run.
- **FR-004**: `check-agents` MUST report tools and MCP servers outside each agent's policy.
- **FR-005**: Spec Kit artifacts MUST be validated against `sdd` settings when Spec Kit is in use.
- **FR-006**: Policy changes MUST be logged in `docs/harness-policies.md`.

### Key Entities

- **Stage policy**: allowed tools, tool budget, Spec Kit commands.
- **Usage**: per-stage calls, errors, response size; total calls.
- **Agent policy**: allowed built-in tools and MCP servers per agent.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: No agent can run a tool outside its stage allow-list (enforced by tests).
- **SC-002**: A looping agent escalates within its stage budget.
- **SC-003**: `check-agents` reports 0 violations on `main`.

## Assumptions

- Agents are cooperative but fallible; the guard protects against loops and drift, not malicious code.
