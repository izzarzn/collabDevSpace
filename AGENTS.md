# AGENTS.md

These rules apply to changes to the Build Room repository itself, not to target repositories built by
Build Room runs (those follow [.github/copilot-instructions.md](.github/copilot-instructions.md)).

- Follow [.specify/memory/constitution.md](.specify/memory/constitution.md); it wins over other conventions.
- New features use Spec Kit: `/speckit-specify` → `/speckit-clarify` → `/speckit-plan` → `/speckit-tasks`
  → `/speckit-analyze` → `/speckit-implement`. Feature folders live in `specs/NNN-feature-name/`.
- Tests: `uv run pytest -q`. Agent policy lint: `uv run buildroom check-agents`. UI: `npm run typecheck` in `ui/`.
- Work on a feature branch; never commit to or force-push the default branch.
