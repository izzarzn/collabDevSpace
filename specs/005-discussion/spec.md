# Feature Specification: Build Discussion and Suggestions

**Feature Branch**: `005-discussion` (retroactive; implemented on `main` before Spec Kit adoption)

**Created**: 2026-12-14

**Status**: Implemented

**Input**: "Teammates comment on a build and suggest changes; the build owner decides suggestions, and an
approved suggestion rebuilds the plan. The owner can attach files for the agents."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Teammates comment and suggest (Priority: P1)

**Why this priority**: Collaboration on a running build without leaving Build Room.

**Independent Test**: Post a comment and a suggestion as a teammate; post a suggestion as the owner.

**Acceptance Scenarios**:

1. **Given** a member with `comment`, **When** they post a 1–2000 character comment, **Then** it appears
   in the discussion window for everyone.
2. **Given** a teammate (not the owner), **When** they post a suggestion, **Then** it is `proposed`.
3. **Given** the owner, **When** they try to post a suggestion on their own build, **Then** it is refused
   (the UI only offers "comment").

---

### User Story 2 - Owner decides suggestions (Priority: P1)

**Acceptance Scenarios**:

1. **Given** a proposed suggestion, **When** the owner marks it `in_progress`, `approved` or `rejected`,
   **Then** the decision, decider and time are recorded.
2. **Given** a rejection without a note, **Then** it is refused.
3. **Given** an approval, **Then** the suggestion is applied as a change request, the run returns to `spec`
   and a new plan is built.
4. **Given** a non-owner or an agent, **When** they decide a suggestion, **Then** it is refused.

---

### User Story 3 - Discussion window with unread count (Priority: P2)

**Acceptance Scenarios**:

1. **Given** the discussion window is closed, **When** new items or Teams notifications arrive, **Then**
   the launcher shows the unread count (capped at "99+").
2. **Given** the window is open, **Then** all messages, including live ones, are marked read.
3. **Given** a Teams channel URL is configured, **Then** the window links to it.

---

### User Story 4 - Owner attaches files (Priority: P3)

**Acceptance Scenarios**:

1. **Given** the owner, **When** they upload an allow-listed file up to 5 MB, **Then** it is stored with a
   sanitised name and secrets masked; at most 10 files per build.
2. **Given** a non-owner, **Then** uploads are refused.

### Edge Cases

- At most 500 discussion items per build; then the user is asked to start a new build.
- Suggestions cannot be posted on finished (completed or cancelled) builds.
- File type is checked by extension and magic bytes.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST support `comment` and `suggestion` items of 1–2000 characters.
- **FR-002**: Only non-owners MUST be able to suggest; only the human owner MUST decide.
- **FR-003**: A rejection MUST include a note; an approval MUST create a change request.
- **FR-004**: Every post and decision MUST be logged as an event.
- **FR-005**: Attachments MUST be owner-only, type- and size-checked, and secret-masked.

### Key Entities

- **Discussion item**: id, kind, text, author, time, status (`proposed`/`in_progress`/`approved`/`rejected`),
  decider, decision time, note, change id.
- **Attachment**: name, type, size, owner.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: An approved suggestion reaches the next plan version without manual copying.
- **SC-002**: No agent or non-owner can decide a suggestion (enforced by tests).

## Assumptions

- Discussion and decisions stay in Build Room; Teams only receives notifications.
