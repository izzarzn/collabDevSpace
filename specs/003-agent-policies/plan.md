# Implementation Plan: Agent Tool Policies and Budgets

**Branch**: `003-agent-policies` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

Policies are data in `pipeline.yaml` (`stages[].tools`, `tool_budget`, `speckit`, `policies`, `sdd`,
`agents`). The engine's guard (`guard_tool`, `note_tool_error`, `note_tool_success`) enforces them on
every MCP call; `harness/agent_policy.py` lints agent files offline through `buildroom check-agents`.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**: Pydantic 2, PyYAML

**Storage**: Usage counters in the run's data (SQLite)

**Testing**: pytest

**Project Type**: Web service + CLI

**Constraints**: Guard adds no extra I/O beyond the run update

## Constitution Check

| Principle | Status |
|---|---|
| I. Harness owns the workflow | Pass |
| III. Least privilege | Pass: this feature implements it |
| V. Test-backed | Pass: `tests/test_policies.py`, `tests/test_workflow.py` |

## Project Structure

```text
pipeline.yaml                 # stages[].tools/tool_budget/speckit, policies, sdd, agents
docs/harness-policies.md      # enforcement matrix and iteration log
harness/
├── workflow.py               # guard_tool, note_tool_error, note_tool_success, budget_warning
├── agent_policy.py           # check-agents lint
└── cli.py                    # `buildroom check-agents`
tests/
├── test_policies.py
└── test_workflow.py
```

**Structure Decision**: Keep policies declarative in `pipeline.yaml`; code only enforces them.

## Complexity Tracking

None.
