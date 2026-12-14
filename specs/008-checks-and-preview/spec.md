# Feature Specification: Sandboxed Quality Checks and UI Preview

**Feature Branch**: `008-checks-and-preview` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "The harness itself runs the target repo's build, test, lint, typecheck and secret checks on the
pushed commit, safely, and keeps the evidence. When checks pass, approvers can click through the built UI
in a sandboxed preview before approving it."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run quality checks safely (Priority: P1)

**Why this priority**: Evidence of passing checks is required to leave `quality` and to open a PR.

**Independent Test**: Run checks on a synthetic repo with a passing and a failing command.

**Acceptance Scenarios**:

1. **Given** a pushed commit on the run branch, **When** the fixer calls `run_quality_checks`, **Then**
   install, build, lint, typecheck, test and secrets steps run and each step records status, reason,
   exit code, duration and a log reference.
2. **Given** a command whose executable is not allow-listed, **Then** it does not run.
3. **Given** a check that prints a secret, **Then** the stored log and the agent output are masked.
4. **Given** a failure, **Then** the agent receives error lines (up to 30) and the tail (15 lines), not the
   full log; the full log, patch and test results are saved as artifacts.

---

### User Story 2 - Preview the built UI (Priority: P2)

**Acceptance Scenarios**:

1. **Given** checks passed on the current commit, **When** an approver opens the preview at `gate_preview`,
   **Then** a link valid for 1 hour serves the built UI with SPA route fallback and a page picker.
2. **Given** `.buildroom/preview.json` in the target repo, **Then** its mocks and storage seed are applied
   so the UI shows synthetic data without a backend.
3. **Given** several app folders, **Then** each is listed as its own page.

---

### User Story 3 - Preview cannot escape the sandbox (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a request with `..`, encoded traversal or a dotfile path, **Then** it is refused.
2. **Given** a preview page, **Then** it is served with a `sandbox` CSP (opaque origin), so it cannot reach
   the dashboard origin, session or API.
3. **Given** the branch head moves or checks have not passed, **Then** no preview link is served.

### Edge Cases

- Unchanged dependency manifests skip the install step with a reason.
- Changes to quality config files (lint, test config) are reported to reviewers.
- Files above 25 MB, configs above 2 MB, more than 50 pages, 500 mocks or 200 live links are refused.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Checks MUST run only allow-listed executables, never through a shell, with a timeout.
- **FR-002**: Check processes MUST NOT receive `GITHUB_`, `GH_`, `TEAMS_`, `BUILDROOM_`, `AZURE_`, `AWS_`,
  `JIRA_` or `ATLASSIAN_` environment variables.
- **FR-003**: Check output MUST be masked and stored as artifacts; agents get a compact digest.
- **FR-004**: Preview links MUST be short-lived, tied to the checked commit and served in an opaque-origin sandbox.
- **FR-005**: Preview MUST refuse traversal and dotfiles.

### Key Entities

- **Check step**: name, policy, status, reason, exit code, duration, command, log reference.
- **Preview link**: token, run, commit, root folder, config, expiry.
- **Preview config**: root, entry, routes, storage seed, mocks.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 0 secrets in stored check logs in tests.
- **SC-002**: 0 preview responses for traversal or dotfile paths.

## Assumptions

- `gitleaks` is installed where the secrets step is required.
- Preview data in `.buildroom/preview.json` is synthetic.
