# Build Room

Build Room is an agent harness that takes a feature idea and turns it into a validated pull request. It runs a fixed, policy-enforced pipeline (scope, spec, plan, build, quality, review, release), with human approval gates. GitHub Copilot custom agents do the work in VS Code. They talk to the harness through an MCP server, and the harness decides what they may do at each step.

> Package: `build-room` 0.1.0 ([pyproject.toml](pyproject.toml)). Pipeline name: `idea-to-pull-request` ([pipeline.yaml](pipeline.yaml)).

## Table of Contents

- [Project Overview](#project-overview)
- [Key Features](#key-features)
- [System Architecture](#system-architecture)
- [Agent Orchestration Lifecycle](#agent-orchestration-lifecycle)
- [Technology Stack](#technology-stack)
- [Repository Structure](#repository-structure)
- [Prerequisites](#prerequisites)
- [Installation and Setup](#installation-and-setup)
- [Environment Configuration](#environment-configuration)
- [Development Workflow](#development-workflow)
- [Application Usage](#application-usage)
- [API Documentation](#api-documentation)
- [MCP Tools](#mcp-tools)
- [Testing](#testing)
- [Deployment](#deployment)
- [Security Considerations](#security-considerations)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [Roadmap](#roadmap)
- [License](#license)

---

## Project Overview

**The problem it solves.** AI coding agents left to themselves can skip steps, wander out of scope, use the wrong tools, loop until they burn their budget, or open pull requests no human has checked. Build Room puts a deterministic workflow engine between the agents and the work:

- Every feature build is a **run** that moves through the stages defined in [pipeline.yaml](pipeline.yaml).
- Agents can leave a stage only when its required evidence exists (spec, plan, passing checks, security scan, review).
- Humans approve the spec, the plan, a UI preview and the release from a web dashboard. Agents can never approve.
- Every state change is recorded in an append-only event log, then turned into a dashboard view, a developer report and a stakeholder summary.

**Objectives**

- Keep each build small: at most 5 acceptance criteria, 8 tasks and 10 changed files.
- Enforce least-privilege tool use per agent and per stage, with cost budgets.
- Produce auditable evidence (patch, check logs, test results, security findings, review) for every pull request.

---

## Key Features

### Implemented

| Feature | Description | Source |
|---|---|---|
| Stage pipeline state machine | Ordered stages with `requires`, gates, `on_reject` targets and a terminal `done` stage | [harness/workflow.py](harness/workflow.py), [harness/pipeline.py](harness/pipeline.py) |
| Human approval gates | Spec, plan, preview and release gates. Approval is checked against role permissions, and agents are refused | [harness/workflow.py](harness/workflow.py) |
| Tool policy enforcement | Per-stage tool allow-lists, per-stage tool budgets, a consecutive-error limit, and escalation when limits are hit | [harness/workflow.py](harness/workflow.py), [harness/mcp_server.py](harness/mcp_server.py) |
| Agent file validation | `buildroom check-agents` checks each `.github/agents/*.agent.md` against the agent policy in `pipeline.yaml` | [harness/agent_policy.py](harness/agent_policy.py) |
| Scope check | Checklist (`who`, `what`, `where`, `done`), limited question rounds, and size limits | [harness/scope.py](harness/scope.py) |
| Spec-Driven Development | Optional GitHub Spec Kit integration; the feature folder is `specs/<run-id>` | [pipeline.yaml](pipeline.yaml) (`sdd`) |
| Repo scan | Clones the target repo, detects the stack and the build/test/lint/typecheck commands | [harness/repo.py](harness/repo.py) |
| Optional knowledge graph context | Queries a repository knowledge graph MCP server over stdio and falls back to search when it is unavailable | [harness/graph_context.py](harness/graph_context.py) |
| Sandboxed quality checks | Only allow-listed executables run, never through a shell. Secrets are stripped from the environment and the output. Patch, logs and test results are captured | [harness/checks.py](harness/checks.py) |
| Security scan gate | KODEM `open_source` and `code` scan results are submitted. New `critical`/`high` findings block the build | [pipeline.yaml](pipeline.yaml) (`security`), [.github/prompts](.github/prompts) |
| AI review gate | A checklist-based review. A failed review sends the run back to `build` | [harness/workflow.py](harness/workflow.py) |
| UI preview | Serves the UI built from the checked commit in a sandboxed iframe through a short-lived link | [harness/preview.py](harness/preview.py) |
| Collaboration | Comments, suggestions (the owner approves or rejects them), change requests, attachments | [harness/workflow.py](harness/workflow.py), [ui/src/Discussion.tsx](ui/src/Discussion.tsx) |
| Event sourcing and projections | SQLite event log mirrored to JSONL. Projected views: `ui_manifest.json`, `dev_report.md`, `stakeholder_summary.md` | [harness/store.py](harness/store.py), [harness/run_store.py](harness/run_store.py), [harness/projector.py](harness/projector.py), [harness/views.py](harness/views.py) |
| Live updates | Server-Sent Events for all events and for each run's manifest | [harness/broadcast.py](harness/broadcast.py) |
| Microsoft Teams notifications | Adaptive Cards posted through a Teams Workflows webhook, with retries | [harness/teams.py](harness/teams.py), [harness/notify.py](harness/notify.py) |
| Optional LLM summaries | An OpenAI-compatible chat endpoint writes the stakeholder summary | [harness/llm.py](harness/llm.py) |
| Authentication | Email and password sign-in for humans (scrypt), bearer agent tokens for MCP, role permissions | [harness/policy.py](harness/policy.py) |
| Metrics | In-process counters and timers at `/api/metrics` | [harness/metrics.py](harness/metrics.py) |

### Not implemented in this repository

- CI/CD workflows. There is no `.github/workflows` folder.
- Database migrations tooling. The SQLite schema is created and upgraded automatically on startup by [harness/store.py](harness/store.py).

---

## System Architecture

Build Room is a single Python process ([harness/api.py](harness/api.py)) that serves:

1. A **REST and SSE API** under `/api` for the dashboard.
2. An **MCP endpoint** at `/mcp` (streamable HTTP, stateless, JSON responses) for the Copilot agents.
3. A **preview server** under `/preview/{token}/...`.
4. The **dashboard** static build (`ui/dist`), mounted at `/` when it exists.

The agents do not run inside the harness. They run in VS Code (GitHub Copilot custom agents in [.github/agents](.github/agents)) and reach the harness and other MCP servers through [.vscode/mcp.json](.vscode/mcp.json).

```mermaid
flowchart LR
    subgraph Human
        U[Builder / Approver<br/>browser]
    end
    subgraph VSCode["VS Code (GitHub Copilot)"]
        C[conductor]
        A[repo-scout / scoper / planner /<br/>builder / fixer / reviewer / releaser]
    end
    subgraph Harness["Build Room process (FastAPI + Uvicorn)"]
        API["/api REST + SSE"]
        MCP["/mcp Build Room MCP tools"]
        PRV["/preview sandbox"]
        ENG[Workflow Engine<br/>workflow.py + pipeline.yaml]
        CHK[Quality checks<br/>checks.py]
        REPO[Git workspace<br/>repo.py]
        PROJ[Projector<br/>projector.py / views.py]
        BC[Broadcaster SSE]
        TEAMS[Teams notifier]
    end
    subgraph Storage["BUILDROOM_DATA_DIR"]
        DB[(SQLite buildroom.db)]
        RUNS[runs/&lt;repo&gt;/&lt;run&gt;/<br/>raw, views, artifacts]
        WS[workspaces/ git clones]
        CACHE[cache/]
    end
    subgraph External
        GH[GitHub]
        KG[Repo KG MCP<br/>stdio, optional]
        LLM[OpenAI-compatible LLM<br/>optional]
        MST[Teams Workflows webhook<br/>optional]
        EXT[Other MCP servers:<br/>Atlassian, GitHub, AiDA, Figma,<br/>Everest, SonarQube, Playwright,<br/>Chrome DevTools]
    end

    U --> API
    U --> PRV
    C --> MCP
    A --> MCP
    C & A --> EXT
    API --> ENG
    MCP --> ENG
    ENG --> DB
    ENG --> CHK
    ENG --> REPO
    REPO --> WS
    REPO --> GH
    ENG --> KG
    DB --> PROJ
    PROJ --> RUNS
    PROJ --> LLM
    DB --> BC --> API
    DB --> TEAMS --> MST
    PRV --> WS
```

### Component responsibilities

| Module | Responsibility |
|---|---|
| [harness/cli.py](harness/cli.py) | The `buildroom` command: `serve`, member management, `check-agents` |
| [harness/api.py](harness/api.py) | FastAPI app, auth middleware, REST/SSE routes, MCP route mount, static UI mount |
| [harness/mcp_server.py](harness/mcp_server.py) | Registers the Build Room MCP tools and wraps each call in policy guards |
| [harness/workflow.py](harness/workflow.py) | `Engine`: run lifecycle, stage transitions, gates, change requests, discussion, escalation, resume, stage results |
| [harness/pipeline.py](harness/pipeline.py) | Loads and validates `pipeline.yaml` (Pydantic models) |
| [harness/scope.py](harness/scope.py) | Scope decisions; spec and plan validation against size limits |
| [harness/repo.py](harness/repo.py) | Clone/checkout, stack and command detection, patch and changed-file capture |
| [harness/checks.py](harness/checks.py) | Runs allow-listed check commands and captures evidence |
| [harness/graph_context.py](harness/graph_context.py) | Optional knowledge graph lookup over stdio MCP |
| [harness/store.py](harness/store.py) | SQLite tables `members`, `sessions`, `runs`, `approvals`, `events` |
| [harness/run_store.py](harness/run_store.py) | Per-run files: `raw/events.jsonl`, `views/`, `artifacts/` |
| [harness/projector.py](harness/projector.py), [harness/views.py](harness/views.py) | Turn events into dashboard and report views; LLM synthesis at milestones |
| [harness/broadcast.py](harness/broadcast.py) | In-process pub/sub for SSE streams |
| [harness/preview.py](harness/preview.py) | Sandboxed preview of the built UI (optional `.buildroom/preview.json` in the target repo) |
| [harness/teams.py](harness/teams.py), [harness/notify.py](harness/notify.py) | Teams Adaptive Card notifications |
| [harness/policy.py](harness/policy.py) | Members, roles, password and token hashing, secret masking |
| [harness/agent_policy.py](harness/agent_policy.py) | Validates agent files against the tool policy |
| [harness/config.py](harness/config.py) | Environment-driven `Settings` |
| [harness/llm.py](harness/llm.py), [harness/http_client.py](harness/http_client.py) | Outbound LLM and HTTP calls with a bounded retry policy |
| [harness/cache.py](harness/cache.py) | Atomic JSON file cache (for example, confirmed feature contexts) |
| [harness/metrics.py](harness/metrics.py) | Counters and timers |

---

## Agent Orchestration Lifecycle

### Pipeline stages

Defined in [pipeline.yaml](pipeline.yaml). The engine enforces this order; agents cannot skip a stage or a gate.

| # | Stage | Agent | Requires to leave | Build Room tools (in addition to always-allowed) | Budget | Spec Kit |
|---|---|---|---|---|---|---|
| 1 | `intake` | conductor | – | – | default (25) | – |
| 2 | `repo_scan` | repo-scout | `repo_profile`, `spec_kit` | `scan_repo`, `save_conventions`, `retrieve_feature_context`, `save_feature_context` | 15 | – |
| 3 | `scope` | scoper | `scope_ready` | `assess_scope`, `record_clarifications` | 20 | – |
| 4 | `spec` | scoper | `spec` | `submit_spec` | 15 | `specify`, `clarify` |
| 5 | `gate_spec` | human (`approve_gate`) | approval | – | – | – |
| 6 | `plan` | planner | `plan` | `submit_plan` | 15 | `plan`, `tasks`, `analyze` |
| 7 | `gate_plan` | human (`approve_gate`) | approval | – | – | – |
| 8 | `build` | builder | – | – | 30 | `implement` |
| 9 | `quality` | fixer | `checks_passed`, `security_passed` | `run_quality_checks`, `submit_security_scan` | 30 | – |
| 10 | `review` | reviewer | `review_passed` | `submit_review` | 10 | – |
| 11 | `gate_preview` | human (`approve_gate`, with UI preview) | approval | – | – | – |
| 12 | `pull_request` | releaser | `pull_request` | `record_pull_request` | 10 | – |
| 13 | `gate_release` | human (`approve_release`) | approval | – | – | – |
| 14 | `done` | – | – | – | – | – |

These tools are always allowed: `start_run`, `get_run`, `list_runs`, `advance_stage`, `log_progress`, `escalate`, `wait_for_approval`. Calls to `escalate` and `wait_for_approval` never count against a budget.

### Run states

```mermaid
stateDiagram-v2
    [*] --> active: start_run
    active --> waiting_approval: advance into a gate stage
    waiting_approval --> active: approve (next stage) / reject (on_reject stage)
    active --> escalated: escalate / budget exceeded / 3 rejected calls in a row / retry limits
    waiting_approval --> escalated: escalate
    escalated --> active: human resume (dashboard)
    active --> completed: release approved, stage done
    completed --> [*]
```

### End-to-end flow: from idea to validated pull request

```mermaid
sequenceDiagram
    autonumber
    actor H as Builder (human)
    participant UI as Dashboard
    participant C as Conductor agent
    participant S as Stage agents
    participant BR as Build Room MCP + Engine
    participant G as Git workspace / checks
    participant X as External MCP (Jira, GitHub, AiDA, KODEM...)

    H->>UI: Start build (title, idea, repos, Jira, links)
    UI->>BR: POST /api/runs
    Note over C,BR: Or the Conductor calls start_run (client_key keeps it idempotent)
    C->>BR: get_run(run_id) → next_step, policy.allowed_tools, context
    C->>S: runSubagent(repo-scout)
    S->>BR: scan_repo → clone, detect stack/commands
    S->>BR: retrieve_feature_context (optional KG) / save_feature_context
    S->>BR: save_conventions, advance_stage
    C->>S: runSubagent(scoper)
    S->>BR: assess_scope (≤2 rounds × ≤5 questions)
    S-->>C: questions (Conductor relays them to the human)
    S->>BR: record_clarifications, advance_stage
    S->>BR: submit_spec (≤5 ACs), advance_stage
    BR-->>UI: gate_spec → waiting_approval
    C->>BR: wait_for_approval
    H->>UI: Approve / reject spec
    C->>S: runSubagent(planner) → submit_plan (≤8 tasks), advance_stage
    H->>UI: Approve plan (gate_plan)
    C->>S: runSubagent(builder) → tests first, commits on run branch
    C->>S: runSubagent(fixer)
    S->>BR: run_quality_checks
    BR->>G: build, test, lint, typecheck, secrets (allow-listed)
    G-->>BR: results + patch + logs
    S->>X: KODEM open_source + code scans
    S->>BR: submit_security_scan
    C->>S: runSubagent(reviewer) → submit_review
    BR-->>UI: gate_preview (sandboxed UI preview)
    H->>UI: Approve preview
    C->>S: runSubagent(releaser)
    S->>X: GitHub: open / update the PR (Jira link)
    S->>BR: record_pull_request, advance_stage
    H->>UI: Approve release (gate_release)
    BR-->>UI: done (status completed)
```

### Validation loops and replanning

The engine sends work back to an earlier stage, and invalidates the results from that stage onward, in these cases:

| Trigger | Sent back to | Limit / escalation |
|---|---|---|
| Gate rejected (`gate_spec` / `gate_plan`) | `spec` / `plan` (`on_reject`) | The rejection comment is stored as feedback |
| Gate rejected (`gate_preview` / `gate_release`) | `build` | The rejection comment is stored as feedback |
| `submit_review` fails (checklist item false or a UI evidence `fail`) | `build` | Findings are passed back as feedback |
| Quality checks fail | Stays in `quality` (the Fixer fixes and re-runs) | Escalates after `checks.max_retries` (3) failed attempts |
| New `critical`/`high` security findings | Stays in `quality` | Escalates after `security.max_rounds` (3) rounds |
| Change request (dashboard) | `change_request_stage` (`spec`), then a new plan | Any pending approval is cancelled |
| Suggestion approved by the owner | Applied as a change request → `spec` | – |
| Tool budget exceeded / 3 rejected calls in a row | – | Run escalates |

```mermaid
sequenceDiagram
    autonumber
    participant F as Fixer / Reviewer
    participant BR as Engine
    actor H as Human
    F->>BR: run_quality_checks
    BR-->>F: failed (attempts_left, compact errors ≤ 2000 chars)
    F->>F: fix code, commit
    F->>BR: run_quality_checks
    alt failed attempts > max_retries
        BR->>BR: status = escalated (Teams card)
        H->>BR: POST /api/runs/{id}/resume (resets budget, errors, attempts)
    else passed
        F->>BR: submit_security_scan → advance_stage
    end
    F->>BR: submit_review(checklist, findings, ui_evidence)
    alt review failed
        BR->>BR: invalidate from build, enter build with feedback
    end
```

### Human-in-the-loop and collaboration

```mermaid
sequenceDiagram
    autonumber
    actor O as Build owner
    actor V as Teammate
    participant UI as Dashboard
    participant BR as Engine
    participant C as Conductor
    C->>BR: advance_stage → gate (waiting_approval)
    C->>BR: wait_for_approval (unmetered)
    V->>UI: comment / suggestion
    UI->>BR: POST /api/runs/{id}/discussion
    O->>UI: approve suggestion
    UI->>BR: POST .../discussion/{item}/decision
    BR->>BR: apply as change request → back to spec
    O->>UI: approve or reject gate (+comment)
    UI->>BR: POST /api/approvals/{id}/decision
    BR-->>C: decision → next stage or on_reject stage
```

Rules enforced by the engine: agents (agent-token members) can never approve gates; only the build owner decides suggestions and adds attachments; the owner cannot make suggestions on their own build; every decision is recorded as an event.

### Context management

- `get_run(run_id, detail)` returns `detail` = `status`, `stage` or `full`. The default returns only the context the current stage's agent needs (`STAGE_CONTEXT` in [harness/workflow.py](harness/workflow.py)), plus `next_step` guidance and `policy` (`allowed_tools`, Spec Kit commands, `feature_dir`).
- Check output returned to agents is truncated to `policies.max_output_chars` (2000). The full logs are saved as run artifacts.
- A `budget_warning` is added once 80% (`budget_warning_ratio`) of a stage's tool budget has been used.
- Spec, plan, checks, security and review results are versioned (append-only), and the current version is shown.
- Knowledge graph lookups are capped (8 files, 6 symbols, 10 tests), checked against the scanned commit, and cached per idea.

### Agents and MCP servers

From `agents:` in [pipeline.yaml](pipeline.yaml), checked with `buildroom check-agents`:

| Agent | Copilot tools | MCP servers |
|---|---|---|
| conductor | agent, runCommands, search, todos | buildroom, atlassian-mcp-server |
| repo-scout | search, runCommands | buildroom, aida-search, aida-graph |
| scoper | search, edit, runCommands | buildroom, atlassian-mcp-server, figma |
| planner | search, edit, runCommands | buildroom, aida-graph, everest |
| builder | search, edit, runCommands, todos | buildroom, everest, figma |
| fixer | search, edit, runCommands | buildroom, sonarqube, chrome-devtools |
| reviewer | search, runCommands (no `edit`) | buildroom, sonarqube, playwright |
| releaser | runCommands, search | buildroom, github, atlassian-mcp-server |

The MCP servers are configured in [.vscode/mcp.json](.vscode/mcp.json). The triggers and setup for each server are in [docs/harness-policies.md](docs/harness-policies.md).

---

## Technology Stack

| Category | Technologies |
|---|---|
| Backend | Python ≥ 3.12, FastAPI ≥ 0.115, Uvicorn ≥ 0.30, Pydantic ≥ 2.8, PyYAML, httpx, truststore |
| Frontend | React 18, TypeScript ~5.6, Vite, React Router 6, TanStack Query 5, `@ceridianhcm/components` and `@ceridianhcm/globalization` (Everest), react-markdown + remark-gfm, lucide-react, pdfmake |
| Database | SQLite (`buildroom.db`) plus per-run JSONL and file storage |
| AI / LLM | Optional OpenAI-compatible chat completions endpoint (default model `gpt-4o-mini`) for summaries |
| Agent orchestration | GitHub Copilot custom agents ([.github/agents](.github/agents)), MCP Python SDK ≥ 1.12, GitHub Spec Kit (optional) |
| Integrations | GitHub, Atlassian (Jira), Microsoft Teams Workflows webhook, AiDA search/graph, Figma, Everest, SonarQube, Playwright, Chrome DevTools, KODEM, repository knowledge graph (`repo-kg-mcp`) |
| DevOps | Docker (multi-stage), Docker Compose, uv, hatchling, gitleaks |
| Testing | pytest ≥ 8 |

---

## Repository Structure

```text
Build-Room/
├── .github/
│   ├── agents/                  # Copilot agents: conductor, repo-scout, scoper, planner,
│   │                            #   builder, fixer, reviewer, releaser
│   ├── prompts/                 # kodem-security-scan.prompt.md (Fixer procedure)
│   └── copilot-instructions.md  # Rules for every Build Room agent
├── .vscode/mcp.json             # MCP server registry used by the agents
├── docs/harness-policies.md     # Enforcement matrix, MCP servers, tool triggers
├── harness/                     # Python package (API, MCP, engine, storage, integrations)
├── specs/teams-integration/     # Feature spec for the Teams integration
├── tests/                       # pytest suite (+ fake_kg_server.py)
├── ui/                          # React + Vite dashboard (built to ui/dist)
├── data/                        # Runtime data (git-ignored): db, cache, runs, workspaces
├── pipeline.yaml                # Stages, gates, budgets, limits, agent policies, roles
├── pyproject.toml / uv.lock     # Python project and lockfile
├── Dockerfile                   # UI build + Python runtime image
├── docker-compose.yml           # Single-service deployment
└── .env.example                 # Environment template
```

---

## Prerequisites

| Requirement | Version / notes |
|---|---|
| Python | ≥ 3.12 |
| uv | To install and run the Python project (`uv.lock` is committed) |
| Node.js | ≥ 20 for the UI (`ui/package.json` `engines`). The Docker image builds it with Node 22 |
| npm access to `@ceridianhcm` | An `.npmrc` with access to the Dayforce Artifactory scope is required to install the UI dependencies |
| Git | Used to clone the target repositories |
| VS Code + GitHub Copilot | To run the agents in [.github/agents](.github/agents) |
| Optional | Docker, gitleaks (secret check), Dayforce VPN (AiDA, Everest), SonarQube token, Teams webhook, LLM endpoint |

---

## Installation and Setup

```bash
# 1. Clone
git clone <repository-url> Build-Room
cd Build-Room

# 2. Python dependencies (includes pytest)
uv sync --extra dev

# 3. Environment
cp .env.example .env      # then edit values (see Environment Configuration)

# 4. Dashboard build (needs an .npmrc for @ceridianhcm)
cd ui
npm ci
npm run build
cd ..

# 5. Create a member (prompts for a password; prints an agent token once)
uv run buildroom add-member alice --role builder --email alice@example.com

# 6. Start the server (API, MCP endpoint and dashboard on :8080)
uv run buildroom serve --host 127.0.0.1 --port 8080
```

> `buildroom serve` does not read `.env` by itself. When running outside Docker, export the variables in your shell first. Docker Compose loads `.env` through `env_file`.

**Database setup:** none required. The SQLite database is created (and upgraded from older schemas) on first start in `BUILDROOM_DATA_DIR`.

**Agent setup in VS Code**

1. Open the repo in VS Code. [.vscode/mcp.json](.vscode/mcp.json) prompts once for `buildroom-agent-token` (from step 5) and `sonarqube-token`.
2. Start the required MCP servers (`buildroom`, `github`, `atlassian-mcp-server`) and any optional servers the target repo needs. See [docs/harness-policies.md](docs/harness-policies.md).
3. Check the agent files: `uv run buildroom check-agents`.
4. Pick the **conductor** agent in Copilot Chat and describe the idea, or start the build from the dashboard.

---

## Environment Configuration

Read by [harness/config.py](harness/config.py) (and `BUILDROOM_LOG_LEVEL` by [harness/cli.py](harness/cli.py)). All variables are optional.

| Variable | Default | Purpose |
|---|---|---|
| `BUILDROOM_DATA_DIR` | `<repo>/data` (`/data` in Docker) | SQLite database, cache, run files, git workspaces |
| `BUILDROOM_PIPELINE` | `<repo>/pipeline.yaml` | Pipeline definition file |
| `BUILDROOM_PUBLIC_URL` | `http://localhost:8080` | Dashboard URL used in Teams cards and links |
| `BUILDROOM_LLM_URL` | unset | OpenAI-compatible endpoint. Without it, LLM summaries are skipped |
| `BUILDROOM_LLM_API_KEY` | unset | API key for the LLM endpoint |
| `BUILDROOM_LLM_MODEL` | `gpt-4o-mini` | Model name |
| `BUILDROOM_SIGNUP_ROLE` | `builder` | Role given to self-registered users |
| `BUILDROOM_SIGNUP_DOMAINS` | unset (any) | Comma-separated list of allowed email domains for sign-up |
| `BUILDROOM_KG_COMMAND` | unset | Knowledge graph MCP command (JSON array or command string). Unset means the graph is off and search is used |
| `BUILDROOM_KG_TIMEOUT` | `120` | Seconds allowed for one graph lookup |
| `BUILDROOM_LOG_LEVEL` | `INFO` | Python log level |
| `GITHUB_TOKEN` | unset | Token for cloning private target repos (read access) |
| `TEAMS_WEBHOOK_URL` | unset | Teams Workflows webhook. Unset means Teams cards are off |
| `TEAMS_POLL_SECONDS` | `15` | How often new events are checked for Teams cards |
| `TEAMS_CHANNEL_URL` | unset | `https://` channel link shown in the cards |

`.env.example` (safe template):

```dotenv
BUILDROOM_PUBLIC_URL=http://localhost:8080
GITHUB_TOKEN=
TEAMS_WEBHOOK_URL=
TEAMS_POLL_SECONDS=15
BUILDROOM_KG_COMMAND=
BUILDROOM_KG_TIMEOUT=120
# Optional
# BUILDROOM_LLM_URL=
# BUILDROOM_LLM_API_KEY=
# BUILDROOM_LLM_MODEL=gpt-4o-mini
# BUILDROOM_SIGNUP_DOMAINS=example.com
```

---

## Development Workflow

```bash
# Backend API + MCP on :8080
uv run buildroom serve --port 8080

# Dashboard with hot reload on :5173 (proxies /api and /preview to :8080)
cd ui && npm run dev

# UI type-check and production build
cd ui && npm run typecheck
cd ui && npm run build

# Tests
uv run pytest

# Validate agent files against pipeline.yaml
uv run buildroom check-agents
```

No linter or formatter is configured in `pyproject.toml` or `ui/package.json`.

Member administration:

```bash
uv run buildroom add-member <name> --role {builder,viewer,release_manager} [--email EMAIL] [--password-stdin]
uv run buildroom set-password <name> [--password-stdin]
uv run buildroom list-members
uv run buildroom remove-member <name>
```

---

## Application Usage

1. **Sign in** at `http://localhost:8080` (or `:5173` in dev). Self sign-up is limited by `BUILDROOM_SIGNUP_DOMAINS`, and passwords need at least 12 characters.
2. **Start a build**: give a title, the idea, 1 to 6 repos (exactly one target), up to 5 Jira keys and up to 10 links.
3. **Run the Conductor** in VS Code. It follows `next_step` from `get_run` and hands each stage to its agent.
4. **Answer scope questions** relayed by the Conductor (at most 2 rounds of 5 questions).
5. **Approve or reject** the spec and the plan in the dashboard. Rejections need a comment, which goes back to the agent.
6. **Follow progress** live. The dashboard shows stages, check results, security findings and the review, and can export reports (Markdown/PDF).
7. **Preview** the built UI in the sandboxed iframe and approve it.
8. **Approve the release** after the pull request is recorded.
9. Anytime: **comment**, **suggest**, **request changes**, **attach files**, or **resume** an escalated run.

### Roles

| Role | Permissions |
|---|---|
| `viewer` | view, comment |
| `builder` | view, comment, start_run, request_change, resume_run, approve_gate, approve_release |
| `release_manager` | same as `builder` |

---

## API Documentation

Base URL: `http://localhost:8080`. Requests use `Authorization: Bearer <token>`. Humans get a session token (valid 12 hours) from `/api/auth/login`; agents use their agent token on `/mcp`.

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/api/health` | Public | Liveness check (used by the Docker healthcheck) |
| POST | `/api/auth/login` | Public | Email + password → session token |
| POST | `/api/auth/signup` | Public | Create account (201) |
| GET | `/api/auth/options` | Public | Sign-up options |
| POST | `/api/auth/logout` | Human | End session (204) |
| GET | `/api/me` | Human | Current member |
| GET | `/api/metrics` | Human | Counters and timers |
| GET | `/api/pipeline` | Human | Loaded pipeline |
| GET | `/api/settings` | Human | Public settings |
| GET | `/api/runs` | Human | List runs |
| POST | `/api/runs` | Human | Start a run (201) |
| GET | `/api/runs/{run_id}` | Human | Run detail |
| POST | `/api/runs/{run_id}/attachments` | Owner | Upload a file (base64, ≤ 5 MB, allow-listed types) |
| GET | `/api/runs/{run_id}/attachments/{filename}` | Human | Download an attachment |
| POST | `/api/runs/{run_id}/discussion` | `comment` | Post a `comment` or `suggestion` (1–2000 chars) |
| POST | `/api/runs/{run_id}/discussion/{item_id}/decision` | Owner | Decide a suggestion (a rejection needs a note) |
| POST | `/api/runs/{run_id}/change-requests` | `request_change` | Change request (5–2000 chars) → back to `spec` |
| POST | `/api/runs/{run_id}/resume` | `resume_run` | Resume an escalated run (`note`) |
| POST | `/api/approvals/{approval_id}/decision` | `approve_gate` / `approve_release` | `approve` or `reject` with `comment` |
| GET | `/api/runs/{run_id}/views/{name}` | Human | `ui_manifest.json`, `dev_report.md`, `stakeholder_summary.md` (`?download=true`) |
| GET | `/api/runs/{run_id}/artifacts/{filename}` | Human | Patches, check logs, test results |
| POST | `/api/runs/{run_id}/reproject` | `resume_run` | Rebuild the views from the event log |
| GET | `/api/runs/{run_id}/preview` | Human | Short-lived preview link and pages |
| GET | `/preview/{token}/{path}` | Link token | Sandboxed preview files |
| GET | `/api/runs/{run_id}/stream` | Human | SSE: `ui_manifest.json` on connect and on every change |
| GET | `/api/stream?after=<id>` | Human | SSE: all events after the given id |
| POST/GET/DELETE | `/mcp` | Agent token | MCP streamable HTTP endpoint |

Example:

```bash
curl -s -X POST http://localhost:8080/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"<password>"}'

curl -s http://localhost:8080/api/runs -H "Authorization: Bearer <session-token>"

curl -s -X POST http://localhost:8080/api/approvals/42/decision \
  -H "Authorization: Bearer <session-token>" -H "Content-Type: application/json" \
  -d '{"decision":"reject","comment":"AC3 must cover the empty state"}'
```

**Errors:** `400` for validation or workflow errors (`HarnessError`, with a readable message), `401` when not authenticated, `403` when permission is denied, `404` when not found, `429` when there are too many open streams for a member, or when login/sign-up is throttled (`Retry-After` header).

---

## MCP Tools

Exposed at `/mcp` by [harness/mcp_server.py](harness/mcp_server.py). Every call is checked against the stage allow-list and budget, and rejected calls count toward the consecutive-error limit.

| Tool | Purpose |
|---|---|
| `start_run` | Create a run (`client_key` makes it idempotent) |
| `get_run` | State, `next_step`, `policy`, stage context (`detail`: `status` / `stage` / `full`) |
| `list_runs` | Runs to resume |
| `scan_repo` | Clone the target repo and detect the stack and commands |
| `save_conventions` | Record the repo conventions summary |
| `retrieve_feature_context` / `save_feature_context` | Optional knowledge graph lookup, then confirm the files read |
| `assess_scope` / `record_clarifications` | Scope decision and the recorded answers or assumptions |
| `submit_spec` / `submit_plan` | Submit the spec (ACs) and the plan (tasks), validated against the limits |
| `run_quality_checks` | Run build/test/lint/typecheck/secrets on the run branch |
| `submit_security_scan` | Report KODEM findings |
| `submit_review` | Review checklist (`acceptance_criteria_tested`, `conventions_followed`, `security_ok`, `no_secrets`), findings, UI evidence |
| `record_pull_request` | Record the PR URL (`https://…/pull/<n>`). Idempotent |
| `advance_stage` | Move forward when the requirements are met |
| `wait_for_approval` | Block until a gate is decided (unmetered) |
| `log_progress` | One-line progress note |
| `escalate` | Stop and ask a human (unmetered) |

---

## Testing

The pytest suite in [tests/](tests) runs against an in-process app with temporary data directories ([tests/conftest.py](tests/conftest.py)). A fake knowledge graph MCP server ([tests/fake_kg_server.py](tests/fake_kg_server.py)) stands in for the real graph.

| File | Covers |
|---|---|
| `test_workflow.py` | Stage transitions, gates, tool guards, budgets, escalation |
| `test_api_and_checks.py` | API endpoints, auth, streams, checks, LLM retries, login throttling |
| `test_auth.py` | Login, sign-up, password rules, token hashing, secret masking |
| `test_discussion.py` | Comments, suggestions, decisions |
| `test_feature_context.py` | Knowledge graph lookup and fallback |
| `test_policies.py` | `pipeline.yaml` validation, agent policy compliance |
| `test_preview.py` | Preview server, `.buildroom/preview.json`, sandbox headers |
| `test_projections.py` | Event → view projections |
| `test_teams.py` | Teams cards and webhook retries |

```bash
uv run pytest                          # full suite
uv run pytest tests/test_workflow.py -q
```

There are no UI unit tests or end-to-end tests. The UI is checked with `npm run typecheck`.

---

## Deployment

### Docker

The [Dockerfile](Dockerfile) has two stages:

1. `node:22-slim` builds `ui/dist`. It needs an `.npmrc` build secret for `@ceridianhcm`.
2. `python:3.12-slim` installs git, Node.js/npm (for JS target repos), gitleaks (`GITLEAKS_VERSION` build arg) and uv, then installs the project. It runs as the non-root user `buildroom` with `BUILDROOM_DATA_DIR=/data`, exposes `8080`, and runs `buildroom serve --host 0.0.0.0 --port 8080`.

The healthcheck requests `http://localhost:8080/api/health`.

```bash
cp .env.example .env    # fill in values
docker compose up -d --build
docker compose exec buildroom buildroom add-member alice --role builder --email alice@example.com
```

[docker-compose.yml](docker-compose.yml) publishes `8080:8080`, loads `.env`, mounts `./data:/data` and uses `restart: unless-stopped`.

The UI stage mounts the build secret `id=npmrc`. To build the image directly:

```bash
docker build --secret id=npmrc,src=$HOME/.npmrc -t buildroom .
```

With Compose, provide the same `npmrc` build secret (for example through a `secrets:` entry in a Compose override), because the committed [docker-compose.yml](docker-compose.yml) does not declare one.

### Production notes

- Set `BUILDROOM_PUBLIC_URL` to the external URL so Teams links work.
- Persist and back up `BUILDROOM_DATA_DIR`. It holds the database, events, artifacts and clones.
- Put the server behind TLS. Build Room serves plain HTTP.
- Limit sign-up with `BUILDROOM_SIGNUP_DOMAINS`.
- No CI/CD pipeline is included.

---

## Security Considerations

### Implemented

- **Authentication:** scrypt password hashing (minimum 12 characters), SHA-256 hashed session and agent tokens, 12-hour sessions, login throttling.
- **Authorization:** role permissions from `pipeline.yaml`. Agents cannot approve gates, and owner-only actions are enforced.
- **Least privilege for agents:** per-agent tools and MCP servers, per-stage tool allow-lists, budgets, and escalation on repeated rejections.
- **Secret handling:** secrets are masked in events, logs, attachments and check output (known values plus patterns for GitHub tokens, AWS keys, Bearer tokens and webhook URLs). Check processes run without `GITHUB_`, `GH_`, `TEAMS_`, `BUILDROOM_`, `AZURE_`, `AWS_`, `JIRA_` and `ATLASSIAN_` environment variables. `gitleaks` runs as the optional `secrets` check.
- **Command execution:** only allow-listed executables run, never through a shell, with a timeout (900 s).
- **Input validation:** Pydantic request models, size limits, filename and path checks (`run_store.py`), attachment type and magic-byte checks, HTTPS-only repository and channel URLs.
- **File permissions:** run directories `0700`, files `0600`.
- **Preview isolation:** sandbox headers and short-lived tokens for the preview link.
- **Container:** runs as a non-root user.

### Recommendations (not enforced by the code)

- Terminate TLS at a reverse proxy.
- Keep `.env` and `.npmrc` out of source control. `.env` is already git-ignored.
- Use a `GITHUB_TOKEN` with read-only scope.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Log says `UI is not built: run 'npm ci && npm run build' in ui/` | Build the UI. Until then the API runs without the dashboard |
| `npm ci` fails on `@ceridianhcm/*` | Add an `.npmrc` with access to the Dayforce Artifactory scope |
| TLS errors (`UnknownIssuer`) with uv behind a corporate proxy | Use `uv sync --system-certs` / `uv run --system-certs`. The harness uses `truststore` for its own outbound calls |
| Run shows `escalated` | Budget, error limit or retry limit was reached. Fix the cause, then **Resume** in the dashboard |
| A tool call is rejected as `action_blocked` | The tool is not allowed in the current stage. Read `next_step` from `get_run` |
| `advance_stage` error | The stage's `requires` are missing. The message says which one |
| Graph context is always empty | `BUILDROOM_KG_COMMAND` is unset or the server is down/stale. Repo Scout falls back to search |
| AiDA servers fail with `invalid_target` after a restart | Known issue, see [docs/harness-policies.md](docs/harness-policies.md) |
| `429` on streams | Too many open SSE connections for one member. Close the extra tabs |
| No Teams cards | Set `TEAMS_WEBHOOK_URL` (a Workflows "Send webhook alerts" URL) |

---

## Contributing

- Follow the agent rules in [.github/copilot-instructions.md](.github/copilot-instructions.md). For runs: work only on the run branch, never push to the base branch, never force-push, and start commit messages with the run id (`[br-xxxxxxxx] T1: ...`).
- Keep changes small and follow the existing module layout in `harness/`.
- When you change `pipeline.yaml` or the agent files, run `uv run buildroom check-agents`.
- Add or update the pytest tests for your change and run `uv run pytest` before opening a PR.
- For UI changes, run `npm run typecheck` (or `npm run build`) in `ui/`.

---

## Roadmap

No roadmap is documented in the repository.

## License

No license file is included in the repository.
