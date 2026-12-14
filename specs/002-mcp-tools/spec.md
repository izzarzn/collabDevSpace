# Feature Specification: Build Room MCP Tools

**Feature Branch**: `002-mcp-tools` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "Copilot agents in VS Code drive runs through an MCP endpoint. Each tool call is authenticated
with an agent token, checked against the stage policy and returns readable errors."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Agent reads the run and its next step (Priority: P1)

The Conductor calls `get_run` and receives the run state, `next_step`, the stage `policy`
(`allowed_tools`, Spec Kit commands, `feature_dir`) and only the context its stage needs.

**Why this priority**: Every agent action starts from `get_run`.

**Independent Test**: Call `get_run` with `detail` = `status`, `stage` and `full` and compare the fields.

**Acceptance Scenarios**:

1. **Given** a run in `plan`, **When** the planner calls `get_run`, **Then** the context contains the
   approved spec but not check logs.
2. **Given** 80% of the stage tool budget used, **Then** the response contains `budget_warning`.

---

### User Story 2 - Agent submits stage evidence (Priority: P1)

Agents submit evidence with stage tools (`scan_repo`, `save_conventions`, `assess_scope`,
`record_clarifications`, `submit_spec`, `submit_plan`, `run_quality_checks`, `submit_security_scan`,
`submit_review`, `record_pull_request`) and move on with `advance_stage`.

**Acceptance Scenarios**:

1. **Given** the `spec` stage, **When** the agent calls `submit_plan`, **Then** the call is blocked
   (`action_blocked`) and the allowed tools are returned.
2. **Given** a PR already recorded, **When** `record_pull_request` is called again with the same number,
   **Then** no duplicate is created.
3. **Given** `start_run` with a `client_key` already used, **Then** the same run is returned.

---

### User Story 3 - Agent waits for humans or work (Priority: P2)

`wait_for_approval` blocks until a gate is decided; `wait_for_work` returns the caller's oldest active run.
Both are unmetered, as is `escalate`.

**Acceptance Scenarios**:

1. **Given** no active runs, **When** `wait_for_work` times out, **Then** it returns no run.
2. **Given** a paused, escalated, waiting or terminated run, **Then** `wait_for_work` does not return it.
3. **Given** a human token, **When** it calls `/mcp`, **Then** the call is refused.

### Edge Cases

- Engine errors (`HarnessError`) are returned as readable `ToolError` messages, not hidden.
- Check output returned to agents is truncated to `policies.max_output_chars` (2000); full logs are artifacts.
- `log_progress` is a one-line note; secrets are masked.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The `/mcp` endpoint MUST accept only agent tokens; human session tokens MUST be refused.
- **FR-002**: Every tool call MUST pass the stage allow-list and budget guard before running.
- **FR-003**: Tool names in `pipeline.yaml` MUST match the tools registered by the server.
- **FR-004**: `start_run` (by `client_key`) and `record_pull_request` (by PR number) MUST be idempotent.
- **FR-005**: `get_run` MUST support `status`, `stage` (default) and `full` detail levels.
- **FR-006**: Tool errors MUST be readable by the agent and MUST NOT leak secrets.

### Key Entities

- **Tool call**: tool name, run, caller (agent member), stage, metered flag, outcome.
- **Agent token**: hashed bearer token bound to a member.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of registered tools are listed in `pipeline.yaml` (enforced by a test).
- **SC-002**: Retrying `start_run` or `record_pull_request` never creates duplicates.

## Assumptions

- Agents use the MCP streamable HTTP transport configured in `.vscode/mcp.json`.
