# Build Room harness policies

Workstream 4 of the hackathon plan: attach the right MCP servers and tools to each agent, set the exact
trigger for each tool, and keep agent sessions short, cheap and inside the AIDLC and Spec-Driven
Development (SDD) rules.

Sources:
- [MCP Servers Integration Guide](https://dayforce.atlassian.net/wiki/spaces/GG/pages/1079182174) and the
  [Approved MCP Servers](https://dayforce.atlassian.net/wiki/spaces/DEVX/pages/924483654) list
- [01 · AIDLC Playbook](https://dayforce.atlassian.net/wiki/spaces/AR1/pages/2679572027), mainly
  07 · Build and verify, 12 · People, decisions and safeguards, 14 · Glossary
- [AIDLC: beginner's guide to Spec Kit](https://dayforce.atlassian.net/wiki/spaces/~71202041f6a69fb0c74750a3ee3a0b6c977c3a/pages/2007334982)

## 1. Summary

| What | Where | How it is enforced |
|---|---|---|
| Approved MCP servers, least-privilege config | `.vscode/mcp.json` | Only servers from the approved list. Secrets are entered once as VS Code inputs and never saved in the repo. |
| Tools each agent may use | `pipeline.yaml` → `agents` | `buildroom check-agents` (and a test) fails if an agent file asks for more |
| Build Room tools allowed per stage | `pipeline.yaml` → `stages[].tools` + `policies.always_allowed_tools` | Harness blocks the call, logs `action_blocked`, returns the allowed list |
| Tool budget per stage visit | `stages[].tool_budget`, `policies.default_tool_budget` | Harness logs `budget_exceeded` and escalates the run |
| Repeated failure without progress | `policies.max_consecutive_errors` (3) | Harness escalates the run after 3 rejected calls in a row |
| Spec Kit is set up in the target repo | requirement `spec_kit` on `repo_scan` | The run cannot leave `repo_scan` until it is set up |
| Spec Kit layout and quality | `pipeline.yaml` → `sdd` | `submit_spec` and `submit_plan` refuse wrong paths, open clarifications, missing tasks.md, or a failed `/speckit.analyze` |
| Exact MCP triggers | `.github/agents/*.agent.md` (summary in section 4) | Written in each agent file and checked during review |

Everything is configured in `pipeline.yaml`. You can change a policy without changing code.

## 2. MCP servers (`.vscode/mcp.json`)

Workspace scope ("Option B" in the integration guide) means every teammate gets the same setup. The agent-mode
limit is 120 tools, so we keep the tool count low in two ways. Servers with many tools are trimmed on the
server side: GitHub only enables the `context,repos,pull_requests,actions` toolsets through the
`X-MCP-Toolsets` header. Each agent also gets only the servers it needs (section 3).

| Server | Type / auth | Required? | Used by | Why |
|---|---|---|---|---|
| `buildroom` | HTTP, Build Room agent token (prompted) | Yes | all | The harness itself |
| `github` | HTTP, OAuth | Yes | releaser | Find or open the run's single PR |
| `atlassian-mcp-server` | HTTP, OAuth (pick dayforce.atlassian.net) | Yes | conductor, scoper, releaser | Jira story intake, Confluence context, one PR-link comment |
| `aida-search`, `aida-graph` | HTTP, OAuth, Dayforce VPN | Optional | repo-scout, planner | Dayforce Core code/Confluence search and dependency impact |
| `sonarqube` | Docker stdio, SonarQube user token (prompted) | Optional | fixer, reviewer | Quality gate and issues as evidence |
| `playwright` | npx stdio, `--isolated` | Optional (needed for UI criteria while `ui_checks.require_observed` is on) | builder, reviewer | Walk through UI acceptance criteria in a real browser |
| `chrome-devtools` | npx stdio, `--isolated` | Optional | fixer | Console and network evidence for failing UI tests |
| `figma` | HTTP, OAuth | Optional | scoper, builder | Design context for a linked frame |
| `everest` | npx stdio, `@ceridianhcm` scope in user `.npmrc`, VPN | Optional | planner, builder | Correct Everest component APIs |

Not configured, on purpose:
- **MSSQL MCP**: it is a preview build and needs database connection strings. Builds use synthetic data
  only, so no stage needs it.
- **Storybook MCP**: Everest MCP already covers Dayforce React components.
- Rejected or pending servers (Context7, Azure, Azure DevOps, LaunchDarkly, Microsoft Learn, ...) are not used.

Setup (once per developer):
1. Open `.vscode/mcp.json` and click **Start** on `buildroom`, `github` and `atlassian-mcp-server`. Paste the
   Build Room agent token (from `buildroom add-member`) and complete the OAuth prompts.
2. Start optional servers only when the target repo needs them. They need Docker (SonarQube), Node.js
   (Playwright, Chrome DevTools, Everest) and the Dayforce VPN (AiDA, Everest).
3. If a second AiDA server fails with `invalid_target`, run *Authentication: Remove Dynamic Authentication
   Providers*, restart VS Code and sign in again. This is a known AiDA issue.
4. Atlassian uses `https://mcp.atlassian.com/v2/mcp` (team decision, 2026-12-07). The Dayforce guide still
   shows `/v1/mcp`. Sign in through the same OAuth flow and pick dayforce.atlassian.net.

## 3. Least privilege per agent (`pipeline.yaml` → `agents`)

| Agent | Built-in tools | MCP servers |
|---|---|---|
| conductor | agent, runCommands, search, todos | buildroom, atlassian-mcp-server |
| repo-scout | search, runCommands | buildroom, aida-search, aida-graph |
| scoper | search, edit, runCommands | buildroom, atlassian-mcp-server, figma |
| planner | search, edit, runCommands | buildroom, aida-graph, everest |
| builder | search, edit, runCommands, todos | buildroom, everest, figma, playwright |
| fixer | search, edit, runCommands | buildroom, sonarqube, chrome-devtools |
| reviewer | search, runCommands (no `edit`) | buildroom, sonarqube, playwright |
| releaser | runCommands, search | buildroom, github, atlassian-mcp-server |
| triage | search (no `edit`, no `runCommands`) | buildroom, figma |

`buildroom check-agents` reads the `tools:` frontmatter of every `.github/agents/<name>.agent.md` file and
reports:
- a built-in tool or MCP server that the policy does not allow for that agent (for example `edit` on the
  Reviewer, or `github/*` outside the Releaser)
- an agent that does not use `buildroom/*`
- a server named in the policy but missing from `.vscode/mcp.json`

`tests/test_policies.py::test_repo_agent_files_follow_policy` runs the same check, so CI catches drift.

## 4. Exact triggers

### Build Room tools (enforced by the harness)

| Tool | Allowed in | Trigger |
|---|---|---|
| `get_run` | always | Start of every agent session and after every subagent returns |
| `start_run` | always (no run yet) | Conductor, new idea. `client_key` makes retries safe. |
| `list_runs` | always | Find a run to resume |
| `advance_stage` | always (the engine checks the stage) | `missing_requirements` is empty |
| `log_progress` | always | One line per task or milestone |
| `escalate` | always, unmetered | Unsafe request, `spec_kit` missing, or stuck |
| `wait_for_approval` | always, unmetered | `status == waiting_approval` |
| `wait_for_work` | always, unmetered | Conductor watch mode: waits (max 55 s per call) for the caller's oldest `active` run. Runs with unanswered scope questions are listed in `waiting_answers` and come back once answered. One watch chat per person: two chats of the same owner can pick up the same run. |
| `scan_repo`, `save_conventions` | `repo_scan` | Once each |
| `retrieve_feature_context`, `save_feature_context` | `repo_scan` | Once each, after `scan_repo` and before reading source files (see below) |
| `assess_scope`, `record_clarifications` | `scope` | Each question round |
| `submit_spec` | `spec` | After `/speckit.specify` (+ `/speckit.clarify`) |
| `submit_plan` | `plan` | After `/speckit.plan` → `/speckit.tasks` → `/speckit.analyze` |
| `submit_ui_check` | `build` | After every push: the Builder's Playwright walk-through on a local server (see UI checks below) |
| `run_quality_checks` | `quality` | After pushing a commit |
| `submit_security_scan` | `quality` | After the checks pass: the baseline once per run, then each checked commit |
| `submit_review` | `review` | After the checklist review |
| `get_ui_preview` | `review` | Before walking through the UI criteria (`ui: true`) with the Playwright MCP |
| `record_pull_request` | `pull_request` | After the PR is found or created |
| `route_feedback` | only while the run is in `triage` | Triage agent, once per triage, with a level for every item |

`get_run` returns `policy.allowed_tools`, `policy.speckit`, `policy.feature_dir`, `policy.tool_budget` and
`policy.tool_calls_used`, so agents don't need to guess what they may call.

### External MCP servers (written in the agent files)

| Agent | Server | Use only when | Never |
|---|---|---|---|
| conductor | Atlassian | The idea is or contains a Jira key. Read the issue once at intake. | Write to Jira |
| repo-scout | AiDA search/graph | The repo is Dayforce Core, or local search can't find the area. Use at most 2 searches + 1 graph query. | Retry without VPN |
| scoper | Atlassian | The idea links a Confluence page or Jira key. Read it once before scoring. | Write |
| scoper | Figma | The idea links a Figma frame. Read that frame only. | Browse other files |
| planner | AiDA graph | The plan changes a public Dayforce Core class or method. Use one dependents query. | |
| planner | Everest | The stack is React and the repo uses `@ceridianhcm/*`. Read docs for the needed components. | |
| builder | Everest | Before using or changing an Everest component. Read only that component. | |
| builder | Figma | For the frame named in the spec. Read it once. | |
| builder | Playwright | The pushed commit changed files matching `ui_checks.ui_paths`. Start the app locally, walk through each `ui: true` criterion on `http://localhost:<port>`, log "UI self-check AC-n" and record it with `submit_ui_check` (enforced by `ui_checked`). | Use the preview link |
| fixer | SonarQube | The failure mentions Sonar/the quality gate, or `sonar-project.properties` exists. Look at changed files only. | Change issue status |
| fixer | Chrome DevTools | A failing UI/e2e test needs console or network evidence. | |
| reviewer | SonarQube | The repo has a Sonar project. Read new issues and the gate. | Change issue status |
| reviewer | Playwright | Every criterion with `ui: true`, and the changed screens when `context.ui_changes` lists UI files: open the `get_ui_preview` link (or a local start when no preview exists), do the scenario and record `observed` evidence. | Edit files |
| releaser | GitHub | Look for an existing PR from the run branch first, then create or update it. | Merge, approve, auto-merge |
| releaser | Atlassian | The idea has a Jira key and no comment mentions the run id. Add one comment. | Change Jira status |
| triage | Figma | A feedback item links a Figma frame. Read that frame once to size the change. | Browse other files |

Shared rules (in `.github/copilot-instructions.md`):
- If a server is unavailable (no VPN, auth error), continue without it, say so, and don't retry more than once.
- Before any outward write, check whether it already exists. The AIDLC calls this a "receipt".

### Repository Knowledge Graph (feature context)

Optional. Set `BUILDROOM_KG_COMMAND` to the stdio command of the Knowledge Graph MCP server (`repo-kg-mcp`),
as a JSON array, e.g. `["uv", "run", "--system-certs", "--directory", "C:/kg", "repo-kg-mcp"]`. The harness
adds `--repo <run workspace> --db <data/cache/kg/<repo hash>.db>`, so one graph per repo is shared by all runs
and indexed incrementally between commits. Only `UV_*` and certificate variables are passed to it, never tokens.
`BUILDROOM_KG_TIMEOUT` (seconds, default 120) caps one lookup, including the first index.

```mermaid
flowchart LR
  scan[scan_repo: clone base_sha] --> r[retrieve_feature_context]
  r -->|status ok| v[verify paths and symbol lines<br/>against the checkout]
  r -->|disabled / stale / unavailable| s[Repo Scout searches as before]
  v --> c[Repo Scout opens only the<br/>returned line ranges]
  c --> save[save_feature_context]
  s --> save
  save --> ctx[context.feature_context for<br/>scope, spec, plan, build]
  save --> cache[(cache: repo + base_sha + idea)]
  cache -.-> r
```

- **Graph first, source is the truth.** `retrieve_feature_context` calls `get_index_status`,
  `retrieve_feature_context` and, for the top 3 code symbols, `get_dependencies` and `get_callers`. Every
  returned file must exist in the run's checkout, and every symbol's name must appear at its line range, or it
  is dropped. If the graph is not at the run's `base_sha`, or fewer than half of its symbols match the source,
  the status is `stale` and nothing from the graph is used.
- **Fallback.** `disabled` (no command), `stale` or `unavailable` (error or timeout) never fail the stage: the
  Repo Scout finds the files with search, as before, and records them with `save_feature_context`.
- **Confirmation.** `save_feature_context` takes the files that matter (`relevant_files`) and the files the
  scout actually opened (`inspected_files`). Paths must exist at the scanned commit. Only the confirmed context
  reaches later stages; graph tests, endpoints and links are kept only for confirmed files.
- **No repeated scanning.** A second `retrieve_feature_context` in the same run returns the stored answer
  (`reused`). A new run with the same idea on the same commit gets the confirmed context from the cache (`cache`).
  `get_run` serves it as `context.feature_context` to the Scoper, Planner and Builder, and `next_step` tells
  them to start there.
- **Audit.** Events `feature_context_retrieved` (graph status, reason, latency, files found/verified) and
  `feature_context_recorded` (source, files, inspected files, metrics). `stage_completed` for `repo_scan` has
  `feature_context_source`; for scope/spec/plan/build it has `feature_context_used`.
- **Metrics** (`/api/metrics`): `repo_scan.with_graph` / `repo_scan.without_graph` (Repo Scout stage time),
  `repo_scan.time_to_context.graph|search`, `graph.session` and `graph.mcp.<tool>` (graph latency),
  `graph.status.<status>`, counters `feature_context.files_discovered`, `.files_inspected`, `.files_relevant`,
  and the gauge `context_reuse_rate` (share of scope/spec/plan/build stages that got a ready context).
  `cache.feature_context.hit|miss` counts cross-run reuse. Each run also keeps `data.feature_context.metrics`
  and `data.context_reuse`.
- Gates, budgets (repo_scan stays 15), retry limits and the other agents are unchanged.

## 5. Budgets and stop rules

| Rule | Value | Behaviour |
|---|---|---|
| Stage tool budget | repo_scan 15, scope 20, spec 15, plan 15, build 35, quality 30, review 10, pull_request 10, others 25 | Counts the run owner's Build Room calls while the run is `active` or in `triage`. When the budget is used up, the harness logs `budget_exceeded` and escalates the run. |
| Fresh budget | on every stage visit, and on human resume | `run.data.usage.<stage>.total_calls` keeps the full history for cost reporting |
| Unmetered | `escalate`, `wait_for_approval` | Stopping and waiting always work. Gate polling is not counted (the run is not `active`). |
| Consecutive rejected calls | 3 per stage | A blocked tool, a missing requirement or a validation error each counts. Any successful call resets the counter. |
| Other members | | Viewers' calls on someone else's run don't use the owner's budget and can't escalate it |
| Check fix attempts | `checks.max_retries` (3) | Unchanged |
| Triage budget | `remediation.triage_tool_budget` (12) | Fresh for every triage; the Conductor's status checks count too. While the run is in `triage` only `route_feedback` and the always-allowed tools work, and only rejected `route_feedback` calls count as errors. |
| Review send-backs | `remediation.max_review_send_backs` (3) per run | The next failed review escalates; resuming hands its findings to triage |

### Feedback triage (`pipeline.yaml` → `remediation`)

A gate rejection, a change request, an approved suggestion or a failed AI review puts the run in status
`triage` (the stage stays). The Conductor hands it to the Triage agent, which calls `route_feedback` with a
level per item: `scope` → spec, `tasks` → plan, `code` → build. The harness moves the run back to the earliest of
those stages (superseding that stage and everything after it) or, when the stage is still ahead, stores the
feedback there and restores the previous status. A gate only allows levels before it; the harness routes on its
own when only one level is possible (e.g. spec approval) or when `remediation.triage` is `false`. Events:
`triage_started`, `feedback_routed` (routes, reasons, `moved_to`, `routed_by`).

- The owner can still decide a pending gate during triage: approving moves on and the waiting feedback is routed
  from the next stage; sending back adds the comment to the same triage. Approving the release is refused while
  feedback waits, because finishing the build would drop it.
- Routing never lifts an escalation: if the run was escalated, it stays escalated (at the new stage if it moved)
  until the owner resumes it. The Triage agent is the only one that decides levels: after a resume it triages
  again (the server's LLM router and the owner's dashboard routing were removed; `remediation.auto_triage` is
  refused).
- At most 20 pieces of feedback wait per triage. The Triage agent has no terminal: `context.triage.diff` is the
  last checked commit's patch (masked, at most 30,000 characters).
- `remediation.speckit` (`[analyze]`, the only command allowed): when the repo uses Spec Kit (or it is required),
  `get_run` in triage returns it in `policy.speckit`, names `/speckit.analyze` in `next_step` and adds
  `context.triage.constitution`. The Triage agent applies the analyze rules read-only (no scripts, no hooks) to
  each item against the constitution, `spec.md`, `plan.md` and `tasks.md`, escalates constitution conflicts, and
  names the affected artifact in each reason. The command counts towards the `spec_kit` repo requirement.
- `remediation.fallback_seconds` (0 = off): feedback still waiting this long (since the server first saw it)
  takes its default level (`routed_by: harness`, `harness/triage_fallback.py`). Escalated and paused runs are
  never routed.

### Quality checks (`pipeline.yaml` → `checks`)

The server runs these on the pushed commit, in this order. Commands come from repo detection only.

| Policy | Checks | Not detected | Detected |
|---|---|---|---|
| `required` | `build`, `test` | fails (`not_detected`) | must pass |
| `required_if_detected` | `lint`, `typecheck` | not run (`skipped`, `not_detected`) | must pass; a missing tool fails too. If the repo scan found the command and the commit removed it: fails (`removed_since_scan`) |
| `optional` | `secrets` (gitleaks) | skipped | must pass; skipped if the tool is missing |

Detection: `typecheck` is a `typecheck`/`type-check` npm script, or `npx --no tsc --noEmit` when `tsconfig.json`
and `typescript` exist; for Python, `mypy` or `pyright` when the repo configures them. Python `lint` is ruff when
configured. .NET, Go and Java type errors fail `build`.

Every step is observable:

| Where | What |
|---|---|
| Events (`raw/events.jsonl`, dashboard Activity and Quality panel, live) | `checks_started` (attempt, commit, planned checks with policy and command), one `check_step` per install/check (status, `reason`, exit code, duration, log ref), then `checks_completed` |
| Artifacts | `attempt-<n>.patch` and `attempt-<n>-<check>.log` (masked) |
| Server log (`buildroom.checks`, level from `BUILDROOM_LOG_LEVEL`, default INFO) | One line per planned set, step and outcome. Never check output. |
| Dev report | Check table with policy and reason, "Not run", quality config changes, UI evidence |
| Agent notes (`log_progress`) | Builder: each local test run. Fixer: failing checks and root cause per attempt. Reviewer: each Playwright scenario. |

Reasons: `not_detected`, `not_installed`, `not_allowed`, `timeout`, `removed_since_scan`, `lockfile_unchanged` (install).

`config_changes` lists changed files that steer lint, typecheck, tests or CI (eslint/prettier/tsconfig/jest/vitest/
playwright config, ruff/mypy/pyright/pytest config, `setup.cfg`, `.github/workflows/*`). Dependency manifests are not
listed; a removed lint or typecheck script still fails as `removed_since_scan`.
It is a warning: the Reviewer must justify each one.

UI checks use the Playwright MCP only (Builder self-check, Reviewer evidence). The Scoper marks criteria that a user
checks in a web page with `ui: true`. `submit_review` takes `ui_evidence` (`ac_id`, `method: observed|code_read`,
`result: pass|fail`, `note`, `url`, `steps`, `expected`, `observed`, `console_errors`, `blocked_reason`); a `fail`
hands the findings to triage. With `ui_checks.require_observed: true` (pipeline.yaml):

| Rule | Behaviour |
|---|---|
| Coverage | Every `ui: true` criterion needs an entry, otherwise `submit_review` is rejected. |
| Observed | Needs `url`, at least one step and `observed`. The url must be a `get_ui_preview` link of this run on the commit that passed the checks (`source: preview`) or a localhost URL (`source: local`); anything else is rejected. |
| Preview token | Redacted (`/preview/<redacted>/...`) before the evidence is stored: the link is a live read grant for an hour. |
| Blocked | `code_read` on a UI criterion needs `blocked_reason` and escalates the run (unless the review fails anyway). A human makes the UI reachable and resumes. |
| Console errors | Stored with the evidence and listed as findings; they do not fail the review on their own. |
| Trust | The harness checks where the Reviewer looked and what it recorded. VS Code calls the Playwright MCP directly, so the browser calls themselves are agent-reported; the preview and release gates are the backstop. |
| UI change | The checks entry keeps `ui_files`: changed files of the checked commit matching `ui_checks.ui_paths` (`context.ui_changes`). If there are any and no criterion has `ui: true`, the review fails and a scope-only triage item sends the run back to the spec. |

Local UI check (Builder). The `build` stage requires `ui_checked` (switch: `ui_checks.require_local_check`).
After pushing, the Builder calls `submit_ui_check(run_id, commit_sha, results)`; `results` uses the `ui_evidence`
shape. The harness syncs its workspace to the commit (it must be on the run branch), diffs it against
`repo_profile.base_sha` and matches the changed files (old and new path of renames) against `ui_checks.ui_paths`
(case-insensitive `fnmatch`, `*` also matches `/`; default `*.html`, `*.htm`, `*.css`, `*.scss`, `*.sass`, `*.less`,
`*.jsx`, `*.tsx`, `*.vue`, `*.svelte`).

| Outcome | When | Behaviour |
|---|---|---|
| `no_ui_change` | No changed file matches | Passes; no browser walk-through needed |
| `needs_ui_criteria` | UI files changed, no `ui: true` criterion | A scope-only triage item sends the run back to the spec (change request) |
| `failed` | A result is `fail` | Stays in build: fix, push, check again |
| `blocked` | A UI criterion is `code_read` with `blocked_reason` (and nothing failed) | Escalates the run |
| `passed` | Every `ui: true` criterion observed and passing | `ui_checked` is met |

The coverage and observed rules above apply; urls must be on localhost (`source: local`). Each call adds a
version of `ui_check` and a `ui_check_recorded` event (dashboard build panel "Local UI check", dev report section
"UI check (local, builder)"). Going back to build (triage, rejected gate) supersedes the check, so it is redone.

KODEM security scan (same stage, after the checks pass). The Fixer follows
`.github/prompts/kodem-security-scan.prompt.md` on the developer's machine and reports with
`submit_security_scan`. `quality` requires `checks_passed` **and** `security_passed`:

| Rule | Behaviour |
|---|---|
| Baseline | Once per run the base commit (`repo_profile.base_sha`) is scanned (`target='baseline'`). |
| Change scan | Must scan the commit whose checks passed. A new commit needs passing checks and a new scan. |
| Pass / fail | Fails only on findings at `security.fail_on` (critical, high) that are not in the baseline (same scan, CVE or rule, package or file). Medium findings are reported only. |
| Fixing | The run stays in `quality`. The Fixer upgrades to the fixed version or fixes the code, pushes, reruns the checks and scans again. Suppressing findings is not allowed. |
| Limits | `security.max_rounds` (3) failed scans; the 4th escalates. A scan that cannot run (auth error, Opengrep prompt, scanner error) escalates at once. Rounds reset on human resume, change requests and when review or release sends the run back. |
| Evidence | Events `security_baseline_recorded`, `security_passed`, `security_failed`; artifacts `security-baseline.txt`, `security-<n>.txt`; dev report section "Security scan (KODEM)"; Quality panel; "Security (KODEM)" section of the pull request. |
| Trust | Counts and findings are reported by the agent (like `/speckit.analyze`). The scanner output is stored, and the human release gate is the backstop. |
| Timing | Each scan reports `duration_s` (stopwatch around the KODEM command). Each change scan stores `timing` from the events: `first` round = passing checks (or baseline) to scan; `fix` round = failed scan → fix pushed (`fix_s`) → checks pass (`checks_s`, all attempts) → scan submitted (`rescan_s`), `total_s`. Shown per round in the dev report and Quality panel; metrics `security.scan.<type>` and `security.fix_round`. |

One-time setup per developer: the KODEM CLI on Path (the Repo Scout warns if this VS Code session cannot find it;
restart VS Code after changing Path), signed in from a
terminal, and Opengrep downloaded once so SAST never prompts.

## 6. AIDLC and SDD mapping

| AIDLC / Spec Kit rule | Build Room implementation |
|---|---|
| People decide, agents prepare (12) | Gates `gate_spec`, `gate_plan`, `gate_preview`, `gate_release`. Only the builder who started the build approves or rejects them. Agents can never approve (agent tokens lose approve permissions). |
| Preview before the PR | `gate_preview` (after review, before `pull_request`) shows the UI built from the commit that passed the checks in a sandboxed iframe (CSP `sandbox`, no same-origin, so it cannot read the dashboard session or call the API). Links are random, read-only, expire after an hour and stop working when the workspace moves to another commit; paths outside the build folder, dot files and `.git` are refused. Single-page apps (Angular, React, Vue) work as built: `<base href>` is rewritten to the link and extension-less paths fall back to `index.html`. Optional `.buildroom/preview.json` (synthetic data only) sets the build folder, entry route, seeded in-memory storage and API mocks so dashboards show demo data without a backend. Only the build's own pages are listed: a page whose file, or a file in its folder, changed between the base and the checked commit (no match means no preview; if the diff cannot be read, all pages are listed). Built apps whose pages live in `dist/` list their routes with `"only_routes": true`. Reject with a comment sends the run back to `build` with that feedback. |
| "A prior yes does not authorize a changed payload" (12) | A change request cancels the pending approval and clears later results. A rejection sends the run back and needs approval again. |
| Implement only approved scope; keep checks honest (07) | Builder follows the approved tasks.md. Fixer never skips or deletes tests, never lowers thresholds and never changes Sonar issue status. |
| Independent review (07) | The AI reviewer is evidence only. The builder who started the build approves the release; the merge on GitHub still follows the repo's own review rules. |
| Distinguish observed results from agent reports (07) | Reviewer records `ui_evidence` per UI criterion as `observed` (Playwright, with url, steps and the observed result on the checked commit's preview) or `code_read` (escalates for UI criteria). Checks run on the server, on the pushed commit. |
| Stop when failure repeats without progress (07, 12) | `max_consecutive_errors`, the tool budget and the check retry limit all escalate to a human |
| Receipt before retrying an outward write (14) | `start_run` `client_key`, a single PR per run, a Jira comment only if none mentions the run id |
| Budgets, work limits, stop controls (12, "proposed autonomy") | Stage tool budgets, size limits (5 AC / 8 tasks / ~10 files) and `escalate` |
| Pin: the source revision behind a run (14) | `repo_profile.base_sha`, and checks record the exact commit sha |
| Constitution = non-negotiable rules (Spec Kit) | `spec_kit` requirement: `.specify/memory/constitution.md` must exist and be filled in. Repo Scout reads it first. Analyze must report `constitution_ok`. |
| AGENTS.md single source of truth (Spec Kit) | Detected in the repo profile and read before other conventions |
| specify → clarify → plan → tasks → analyze → implement | `spec` stage: `specify, clarify`. `plan` stage: `plan, tasks, analyze`. `build` stage: `implement`. Triage: `analyze` (read-only, `remediation.speckit`). Shown in `policy.speckit` and `next_step`. |
| Spec artifacts in git | `specs/<run-id>/spec.md`, `plan.md`, `tasks.md` are required paths, committed with the code |

### Running Spec Kit commands inside Build Room

Agents run Spec Kit commands themselves. They read `.github/agents/speckit.<cmd>.agent.md` (or the matching
prompt file) and follow it in the same session. This uses no extra subagent and keeps the context inside one
stage. Build Room overrides Spec Kit on three points:
- **Feature folder:** `SPECIFY_FEATURE_DIRECTORY=specs/<run-id>`. Spec Kit (current versions) supports
  this override, so the folder is independent of the branch name. `.specify/feature.json` is never committed.
- **Git:** Build Room owns the branch (`buildroom/<run-id>-<slug>`). Skip `speckit.git.*` hooks and
  handoffs.
- **Questions:** `clarify` questions go back to the Conductor, which asks the user. They are not answered
  inside the subagent.

### Prerequisites for a target repo (done once, by a human, on the base branch)

```powershell
uv tool install specify-cli --from git+https://github.com/github/spec-kit@v0.12.4 --force --system-certs
specify init --here --ai copilot --script ps
# then fill in .specify/memory/constitution.md (/speckit.constitution) and add AGENTS.md
```

If any of this is missing, `scan_repo` reports it in `profile.spec_kit`. The run stays in `repo_scan`, and
the Repo Scout escalates with the exact gap.

### Turning the `specify init` requirement on and off

One switch in `pipeline.yaml`:

```yaml
sdd:
  require_spec_kit: true   # ON (default)
```

| | `require_spec_kit: true` (ON) | `require_spec_kit: false` (OFF) |
|---|---|---|
| Repo **with** `.specify/` | Spec Kit commands are used | Spec Kit commands are used |
| Repo **without** `.specify/` | The run stops at `repo_scan` and escalates: "run `specify init`" | The run continues. `policy.speckit` is empty, and agents write `spec.md`, `plan.md` and `tasks.md` themselves in the same folder with the same sections, and do the analyze check themselves. |
| Folder `specs/<run-id>/`, no open clarifications, tasks.md + analysis in `submit_plan` | Enforced | Still enforced |
| Constitution filled in | Required | Not required |

After changing the switch, restart the Build Room server (`buildroom serve` or `docker compose restart`).
The pipeline is read at start-up. Runs already in progress use the new value at their next tool call.

When to use OFF: practice repos that haven't been initialised, or a quick demo. For the judged run, keep it ON
so the spec, plan and tasks come from Spec Kit.

To turn off the SDD file rules too (paths, tasks.md, analysis), remove the whole `sdd:` section. Then
`require_spec_kit` defaults to ON again. Keep the section and set `require_spec_kit: false` instead.

## 7. Integration with the other workstreams

| Workstream | What this work gives you |
|---|---|
| 1 · Logging / versioned artifacts | New diary events: `action_blocked` (tool not allowed), `budget_exceeded`, `run_escalated` with a policy reason. `run.data.plan.analysis` and `tasks_path` are versioned with the run. |
| 2 · UI | `GET /api/runs/{id}` now has `policy` (allowed tools, Spec Kit commands, budget used/total) and `run.data.usage` (calls per stage) for a cost/efficiency panel. Stage list unchanged. |
| 3 · Agent efficiency | Agents get `allowed_tools` + `next_step` instead of guessing. The Conductor passes only run id + next_step + policy to subagents. GitHub toolsets are trimmed. Rejected calls now return the harness message instead of a generic error. |
| 5 · Documentation | This file: business-facing summary in section 1, details below |
| 6 · Teams | Escalations from budgets/error limits go through the existing `Notifier` (Teams webhook) |

## 8. Known limits and bottlenecks

- External MCP triggers can't be enforced at runtime. VS Code calls those servers directly, not through
  the harness. The least-privilege lists (checked by `check-agents`) limit *which* servers each agent can
  use. *When* to call them is an instruction in the agent file.
- The budget counts Build Room calls only, not model tokens or external MCP calls. It is a proxy for session
  cost. Token cost is the agent-efficiency workstream's area.
- `open_clarifications` and the `analysis` counts (`critical`, `high`, `constitution_ok`) are reported by the
  agent, and the harness works with those numbers as given (team decision, iteration 2). They are stored
  with the run, so the builder sees them at the spec and plan gates. The human gates are the backstop.
- Spec Kit's `tasks` template tends to produce many tasks. The Planner must merge them into 8 or fewer, or
  `submit_plan` refuses them.

## 9. Iteration log

### Iteration 1 (2026-12-07)
Research:
- Read the hackathon plan (`Build-Room-Plan.docx`), the base repo, the MCP Integration Guide and its 7 child
  guides (AiDA, GitHub, Atlassian, MSSQL, SonarQube, Figma, Everest), the Approved MCP list, the AIDLC
  Playbook (01, 02, 05, 06, 07, 12, 14) and the Spec Kit beginner's guide.
- Checked Spec Kit's current `common.ps1` and `specify` command. `SPECIFY_FEATURE_DIRECTORY` lets Build
  Room keep `specs/<run-id>` with its own branch names.
- Checked the GitHub remote MCP docs for toolset headers (`X-MCP-Toolsets`).

Decisions confirmed with the requester:
- Spec Kit is **required** in the target repo (`specify init`). Agents delegate to the Spec Kit
  agent/prompt files.
- All optional approved MCPs are configured: AiDA, SonarQube, Playwright, Figma, Everest, Chrome DevTools.
- **No new pipeline stage.** The analyze check is part of `submit_plan`, so the UI stage list doesn't change.
- Enforced: per-stage tool allow-list, error-limit escalation, per-stage tool budget, agent-file lint.
- Work happens on branch `feature/harness-policies`, uncommitted, for review.

Changes:
- `.vscode/mcp.json`: 10 approved servers with secret inputs; GitHub toolsets trimmed.
- `pipeline.yaml`: `stages[].tools/tool_budget/speckit`, `sdd`, `policies`, `agents`, requirement `spec_kit`.
- `harness/pipeline.py`: models and validation for the sections above. `HARNESS_TOOLS` and `SPECKIT_COMMANDS`.
- `harness/repo.py`: `detect_spec_kit()` (initialised, constitution filled in, available commands, AGENTS.md).
- `harness/workflow.py`: `guard_tool`, `note_tool_error`, `note_tool_success`, `spec_kit` requirement, SDD checks
  in `submit_spec`/`submit_plan`, `policy` block in `view()`, Spec Kit hint in `next_step`, budgets reset on
  stage entry and on resume.
- `harness/scope.py`: `Analysis` model.
- `harness/mcp_server.py`: every run-scoped tool runs inside `policy(...)`. `submit_spec` takes
  `open_clarifications`. `submit_plan` takes `tasks_path` and `analysis`.
- **Bug found and fixed:** the MCP library hid the text of every `HarnessError` ("Error executing tool
  X"), so agents never saw *why* a call failed or what to do next. They are now re-raised as `ToolError`,
  and agents receive the harness message. This directly cuts blind retries (cost).
- `harness/agent_policy.py` + `buildroom check-agents`: least-privilege lint of agent files.
- Agent files: tool lists match the policy, exact MCP triggers, Spec Kit flow (Scoper: specify/clarify,
  Planner: plan/tasks/analyze, Builder: implement), constitution-first conventions.
- `.github/copilot-instructions.md`: shared sections on tool policy and running Spec Kit inside Build Room.
- Tests: existing workflow tests updated to the Spec Kit layout. New `tests/test_policies.py` (13 tests) and an
  end-to-end MCP test showing a blocked tool reaches the agent with its message. 33/33 pass.

Next (proposed):
- Add a cost panel to the UI using `run.data.usage` (with workstream 2).

### Iteration 2 (2026-12-07)
Decisions:
- Atlassian MCP stays on `/v2/mcp`.
- `specify init` gets one on/off switch: `sdd.require_spec_kit`.
- The harness trusts the numbers agents report in `submit_spec` (`open_clarifications`) and `submit_plan`
  (`analysis`). It does not read `spec.md` or `tasks.md` itself. The approvers review the files at the gates.

Changes:
- `harness/pipeline.py`: `SddRules.require_spec_kit` (default `true`).
- `harness/workflow.py`: the `spec_kit` requirement only applies when the switch is ON. `policy.speckit` and
  the Spec Kit hint in `next_step` are empty when the switch is OFF and the repo has no `.specify/`.
- `.github/copilot-instructions.md`: fallback for agents when `policy.speckit` is empty (write the same files
  and do the analyze check themselves).
- Tests: 2 new switch tests. 35/35 pass.

### Iteration 3 (2026-12-09)
Decision:
- Spec, plan and release approvals go to the builder who started the build. The `approver` role is removed.

Changes:
- `harness/workflow.py`: `decide` only accepts the run owner (with the gate's permission). Anyone else is
  blocked and logged. Agents still can never approve.
- `pipeline.yaml`: `allow_self_approval` removed; `approver` role removed; viewers can no longer approve.
- `harness/store.py`: existing `approver` members are migrated to `builder` on start-up.
- UI: the approval card is shown to the build's owner only.

### Iteration 4 (2026-12-09)
Decisions:
- `lint` and `typecheck` are mandatory when detected and not run otherwise (`checks.required_if_detected`).
- Playwright stays MCP-only (Builder self-check, Reviewer evidence enforced per `ui: true` criterion). KODEM stays
  an IDE extension used by the build owner
  (superseded in iteration 5).
- Quality config changes are a warning for the Reviewer, not a failure.

Changes:
- `harness/repo.py`: `typecheck` detection (npm script / tsc, mypy, pyright) and configured ruff lint.
- `harness/checks.py`: check policies and reasons, `checks_started`/`check_step` events, server log lines,
  recorded install skips, `config_changes`.
- `harness/workflow.py`, `harness/mcp_server.py`: step events, `ui_evidence` in `submit_review`,
  `config_changes` in the review context.
- Views and UI: policy/reason columns, live attempt progress, config changes, UI evidence.

### Iteration 5 (2026-12-09)
Decisions:
- The KODEM scan is part of the `quality` stage, run by the Fixer after the checks pass. No new stage.
- Only new critical/high findings (compared with a baseline scan of the base commit) fail. 3 failed rounds,
  then escalation. The scan procedure only works inside a Build Room run.

Changes:
- `pipeline.yaml`: `quality` requires `security_passed`, allows `submit_security_scan`, budget 30; `security:` rules.
- `harness/workflow.py`, `harness/mcp_server.py`: `submit_security_scan`, baseline diff, sha binding, rounds limit.
- Views and UI: security entries in Testing, dev report section, Quality panel box.
- Agents: the KODEM procedure moved to `.github/prompts/kodem-security-scan.prompt.md` (the Fixer follows it);
  Repo Scout warns if the CLI is missing; Reviewer reads the result.

### Cleanup (2026-12-10)
- Removed: unused `SEVERITIES`, duplicate `artifact_ref` on scan results, full findings in scan events (kept in
  run data), live attempt-progress views (the Activity feed shows each `check_step`), `package.json` and
  `pyproject.toml` from `config_changes`.
- The Repo Scout no longer escalates when the KODEM CLI is missing; it warns, and the quality stage escalates.

### Iteration 6 (2026-12-14): local UI check on every UI change (specs/010-ui-local-check)
Decisions:
- The harness, not the agent, decides what a UI change is: the pushed commit's changed files matching
  `ui_checks.ui_paths`.
- The Builder must record a passing local Playwright check before leaving `build`; the Reviewer is held to the same
  rule. UI changes without `ui: true` criteria go back to the spec. No screenshots, no new dependency.

Changes:
- `pipeline.yaml`: `build` requires `ui_checked`, allows `submit_ui_check`, budget 35; `ui_checks.require_local_check`
  and `ui_checks.ui_paths`.
- `harness/workflow.py`, `harness/mcp_server.py`: `submit_ui_check`, `record_ui_check`, versioned `ui_check`,
  `ui_files` on checks and review, `context.ui_check` (build) and `context.ui_changes` (review).
- Views and UI: "Local UI check" box in the build panel (shared table with the review panel), dev report section.
- Agents: Builder step order (push, local walk-through, `submit_ui_check`, advance); Reviewer and Scoper notes.
