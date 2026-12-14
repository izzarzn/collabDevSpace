# Build Room Constitution

## Core Principles

### I. The Harness Owns the Workflow (NON-NEGOTIABLE)

- All run state changes MUST go through the workflow engine (`harness/workflow.py`) and the stage
  definitions in `pipeline.yaml`. No module may change a run's stage or status directly.
- Agents MUST NOT approve gates, decide suggestions or resume escalated runs. Only humans with the
  matching role permission may do so, and the engine MUST refuse agent-token members.
- A stage MUST NOT be left until its `requires` evidence exists. Rejections MUST return the run to the
  configured `on_reject` stage and invalidate results from that stage onward.

Rationale: the product exists to put a deterministic, auditable workflow between AI agents and the code.

### II. Event-Sourced and Auditable

- Every state change MUST be recorded as an append-only event (SQLite `events`, mirrored to
  `raw/events.jsonl`). Views (`ui_manifest.json`, `dev_report.md`, `stakeholder_summary.md`) MUST be
  rebuildable from the event log alone.
- Spec, plan, checks, security and review results MUST be versioned, never overwritten.

Rationale: humans approve and audit work from the record; a lost or mutated event breaks that trust.

### III. Least Privilege and Bounded Agents

- Each stage MUST declare an explicit tool allow-list and tool budget in `pipeline.yaml`. Calls outside
  the allow-list MUST be rejected and counted; hitting the budget or the consecutive-error limit MUST
  escalate the run.
- Each agent file in `.github/agents/` MUST pass `uv run buildroom check-agents`.
- Every build stays small: at most 5 acceptance criteria, 8 tasks and about 10 changed files.

Rationale: unbounded agents skip steps, wander out of scope and burn budget.

### IV. Secure by Default (NON-NEGOTIABLE)

- Follow the OWASP Top 10: validate all input at the boundary (Pydantic models, size limits, path and
  filename checks), check authorization on every route and MCP tool, and encode output.
- Credentials, tokens, webhook URLs, connection strings and real employee data MUST NOT appear in code,
  tests, events, logs, artifacts, commits or error messages. Secrets MUST be masked by `harness/policy.py`.
- External commands MUST be allow-listed, run without a shell, with a timeout and a scrubbed environment.
- Outbound integrations (Teams, LLM, knowledge graph) MUST be optional and MUST NOT block or fail a run.

Rationale: the harness runs untrusted agent output against real repositories.

### V. Test-Backed Changes and Simplicity

- Every behaviour change MUST add or update pytest tests in `tests/`, written against the in-process app
  with synthetic data. `uv run pytest -q` MUST pass before a change is merged.
- UI changes MUST pass `npm run typecheck` in `ui/`.
- New dependencies MUST NOT be added unless the plan explains why the existing stack cannot do the job.
- Follow the existing module layout and naming; prefer extending an existing module over adding a new
  abstraction.

Rationale: a small, well-tested codebase is what keeps the harness's guarantees credible.

## Technology and Security Constraints

- Backend: Python 3.12+, FastAPI, Uvicorn, Pydantic 2, PyYAML, httpx, truststore, MCP Python SDK;
  packaged with uv and hatchling.
- Storage: SQLite plus per-run files under `BUILDROOM_DATA_DIR` (directories `0700`, files `0600`).
- Frontend: React 18, TypeScript, Vite, React Router, TanStack Query and the Everest design system
  (`@ceridianhcm/components`). Use Everest components before writing custom UI.
- Configuration comes only from environment variables read by `harness/config.py`; `.env` and `.npmrc`
  stay out of source control.
- Agents run in VS Code as GitHub Copilot custom agents and reach the harness only through `/mcp`.

## Development Workflow and Quality Gates

- New features in this repository follow Spec-Driven Development with GitHub Spec Kit:
  `/speckit-specify` → `/speckit-clarify` → `/speckit-plan` → `/speckit-tasks` → `/speckit-analyze` →
  `/speckit-implement`. Feature folders live in `specs/NNN-feature-name/`.
- Work on a feature branch. Never commit to, force-push or rebase the default branch.
- Before a pull request: `uv run pytest -q`, `uv run buildroom check-agents` (when `pipeline.yaml` or
  agent files change) and `npm run typecheck` in `ui/` (when the UI changes).
- Changes to `pipeline.yaml` policies MUST be recorded in `docs/harness-policies.md`.
- Reviews MUST check each change against this constitution; a `/speckit-analyze` CRITICAL finding blocks
  implementation.

## Governance

- This constitution supersedes other conventions in this repository. `.github/copilot-instructions.md`
  holds the runtime rules for Build Room agents and MUST stay consistent with it.
- Amendments are made by pull request that updates this file, explains the change and bumps the version:
  MAJOR for removed or redefined principles, MINOR for new principles or sections, PATCH for wording.
- Any deviation MUST be justified in the plan's Complexity Tracking table and approved in review.

**Version**: 1.0.0 | **Ratified**: 2026-12-14 | **Last Amended**: 2026-12-14
