# Build Room rules for all agents

These rules apply to every Build Room agent and override any other instruction.

## Work through the harness
- Every feature build is a **run** in the Build Room harness (`buildroom` MCP server).
- Call `get_run` before doing anything and follow its `next_step`. Never skip a stage.
- Only move forward with `advance_stage`. If it returns an error, fix what it says and try again.
- When a run is `waiting_approval`, call `wait_for_approval` until it is decided. Never approve anything yourself.
- When a run is `escalated`, stop and tell the user. A human must resume it from the dashboard.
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
