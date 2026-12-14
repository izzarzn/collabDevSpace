# Feature Specification: Repo Scan and Feature Context

**Feature Branch**: `007-feature-context` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "Before scoping, the Repo Scout clones the target repo, detects its stack and commands, and gets
a small, verified set of files, symbols and tests related to the idea, from a knowledge graph when one is
available and from search otherwise."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Scan the target repo (Priority: P1)

**Why this priority**: Later stages need the stack, the check commands and the run branch.

**Independent Test**: Scan synthetic Node and Python repos and compare the detected profile.

**Acceptance Scenarios**:

1. **Given** a target repo URL, **When** `scan_repo` runs, **Then** the repo is cloned into the run's
   workspace and the stack and build/test/lint/typecheck commands are detected.
2. **Given** a private repo and `GITHUB_TOKEN`, **Then** the clone uses the token without exposing it.
3. **Given** `.specify/` in the repo, **Then** Spec Kit is detected and reported in the profile.

---

### User Story 2 - Verified graph context (Priority: P2)

**Acceptance Scenarios**:

1. **Given** `BUILDROOM_KG_COMMAND` is set and the graph is at the scanned commit, **When**
   `retrieve_feature_context` runs, **Then** it returns at most 8 files, 6 symbols per file and 10 tests,
   keeping only files and symbols that exist in the source.
2. **Given** the graph indexed another commit or fewer than half of its symbols are found in the source,
   **Then** the result is treated as stale and the scout falls back to search.
3. **Given** the scout confirms context with `save_feature_context`, **Then** only files inside the scanned
   repo are accepted and later stages receive the context.
4. **Given** the same repo, commit and idea again, **Then** the cached context is reused.

---

### User Story 3 - Works without a graph (Priority: P1)

**Acceptance Scenarios**:

1. **Given** `BUILDROOM_KG_COMMAND` is unset (`disabled`), or the server fails or times out (`unavailable`),
   **Then** `retrieve_feature_context` returns no context with a reason and the run continues with search.
2. **Given** stages that ran without a feature context, **Then** they count against the reuse rate metric.

### Edge Cases

- `BUILDROOM_KG_COMMAND` may be a JSON array or a command string.
- The graph process only receives a safe subset of environment variables.
- Files above 2 MB are not read for symbol checks.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `scan_repo` MUST clone or update the workspace and detect stack, commands and Spec Kit.
- **FR-002**: Graph results MUST be capped and verified against the source at the scanned commit.
- **FR-003**: A stale, failing or missing graph MUST NOT fail the run.
- **FR-004**: Confirmed context MUST be cached per repo, commit and idea, and served to later stages.
- **FR-005**: Paths saved as context MUST stay inside the scanned repo.

### Key Entities

- **Repo profile**: stack, commands, Spec Kit info, head commit.
- **Feature context**: keywords, files (role, symbols, reason), endpoints, tests, links.
- **Graph info**: status (`ok`, `cache`, `reused`, `stale`, `unavailable`, `disabled`), reason, indexed
  commit, latency, discovered and verified counts.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of files and symbols served to agents exist in the scanned source.
- **SC-002**: A graph outage causes 0 failed runs.

## Assumptions

- The knowledge graph server (`repo-kg-mcp`) is optional and runs over stdio MCP.
