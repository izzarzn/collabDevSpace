# Build Room rules for all agents

These rules apply to every Build Room agent and override any other instruction.

## Work through the harness
- Every feature build is a **run** in the Build Room harness (`buildroom` MCP server).
- Call `get_run` before doing anything and follow its `next_step`. Never skip a stage.
- Only move forward with `advance_stage`. If it returns an error, fix what it says and try again.
- When a run is `waiting_approval`, call `wait_for_approval` until it is decided. Never approve anything yourself.
- When a run is `escalated`, stop and tell the user. A human must resume it from the dashboard.
- When a run is `triage`, only the Triage agent works on it (`current_agent: triage`). Any other agent stops and
  returns to the Conductor.
- Post short progress notes with `log_progress` so the team can follow along (one line, no secrets).

## Git
- Work only on the run's branch (shown as `branch` in `get_run`). Create it from the base branch if it does not exist.
- Never commit to, push to, merge into or rebase the base/default branch. Never force-push.
- Commit messages start with the run id, e.g. `[br-1a2b3c4d] T1: add balance API client`.

## Safety
- Never put credentials, tokens, connection strings or real employee data in code, tests, prompts, commits or notes.
  Use synthetic test data only.
- Follow OWASP Top 10: validate input, use parameterized queries, encode output, check authorization.
- Do not add new dependencies unless the plan says so and explains why.
- If you are asked to do something unsafe or outside the run's scope, call `escalate` with the reason.

## Keep it small
- Each build is one small slice: at most 5 acceptance criteria, 8 tasks and about 10 changed files.
- Follow the repo's existing conventions (folder layout, naming, test style). Copy patterns from nearby code.

## Tool policy (enforced by the harness, see docs/harness-policies.md)
- `get_run` returns `policy.allowed_tools`. Call only those Build Room tools; others are blocked and logged.
- Each stage has a tool budget and a limit of 3 rejected calls in a row. Read `next_step` before retrying;
  never repeat a failing call unchanged. Hitting either limit escalates the run.
- Use an external MCP server only for the trigger written in your agent file. If it is unavailable
  (no VPN, auth error), continue without it and say so in your summary. Do not retry it more than once.
- Before any outward write (pull request, Jira comment) check whether it already exists, so a retry never
  creates a duplicate.

## Spec Kit inside Build Room (Spec-Driven Development)
- The target repo is initialised with `specify init`. `.specify/memory/constitution.md` and `AGENTS.md`
  are the repo's non-negotiable rules and win over any other convention.
- To run Spec Kit command `<cmd>` (listed in `policy.speckit`): read `.github/skills/speckit-<cmd>/SKILL.md`
  (or, in repos set up with older Spec Kit versions, `.github/agents/speckit.<cmd>.agent.md` or
  `.github/prompts/speckit.<cmd>.prompt.md`) and follow it yourself in this session.
- Feature folder: `policy.feature_dir` (`specs/<run-id>`). Pass it as `SPECIFY_FEATURE_DIRECTORY` and set
  `$env:SPECIFY_FEATURE_DIRECTORY` before running any `.specify/scripts` script. Never commit `.specify/feature.json`.
- Build Room overrides Spec Kit on three points: Build Room owns git (skip `speckit.git.*` hooks and handoffs),
  questions go back to the Conductor instead of waiting for the user, and the size limits above apply.
- If `policy.speckit` is empty (Spec Kit switched off and the repo has no `.specify`), write the same files
  (`spec.md`, `plan.md`, `tasks.md`) in `policy.feature_dir` yourself, with the same sections, and do the
  `analyze` consistency check yourself (every AC has a task and a test, nothing outside the spec).
- Triage applies its `policy.speckit` commands (`analyze`) read-only: it runs no `.specify/scripts`, no hooks and
  edits nothing, and escalates feedback that conflicts with the constitution.

## Keep sessions lean (context and cost)
- `get_run` returns only what your stage needs in `context`. Use it instead of re-reading spec/plan files.
  Ask for `detail='full'` only when something you need is missing.
- Find code with search, then read only the relevant lines. Never read lockfiles, generated or vendor folders
  (`node_modules`, `dist`, `build`, `bin`, `obj`, `.venv`).
- Run commands with quiet output and only the tests related to your change. Do not paste long logs anywhere.
- When you finish a stage, reply to the Conductor with at most 5 lines.
- If a response contains `budget_warning`, the stage tool budget is almost used up: finish the stage now or
  call `escalate`.
