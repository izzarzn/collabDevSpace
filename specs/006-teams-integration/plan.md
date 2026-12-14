# Implementation Plan: Microsoft Teams Milestone Notifications

**Branch**: `006-teams-integration` (retroactive) | **Date**: 2026-12-14 | **Spec**: [spec.md](./spec.md)

## Summary

A background notifier polls the event log every `TEAMS_POLL_SECONDS` (default 15), maps `run_started` and
`pull_request_recorded` to Adaptive Cards and posts them to a Teams Workflows webhook. Failures are retried
on later ticks up to 3 attempts, and outcomes are logged as events.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**: httpx, truststore (existing)

**Storage**: Events in SQLite (cursor and idempotency keys)

**Testing**: pytest with a mocked webhook (`tests/test_teams.py`)

**Project Type**: Web service background task

**Constraints**: 3 attempts, 40 s deadline per send; never block or fail a build

## Constitution Check

| Principle | Status |
|---|---|
| II. Event-sourced | Pass: cards driven by and logged to the event log |
| IV. Secure by default | Pass: webhook URL masked; integration optional and non-blocking |
| V. Test-backed | Pass |

## Project Structure

```text
harness/
├── teams.py      # WebhookClient, TeamsNotifications, card builders
├── config.py     # TEAMS_WEBHOOK_URL, TEAMS_POLL_SECONDS, TEAMS_CHANNEL_URL, URL cleaning
└── api.py        # starts the notifier when configured
tests/
└── test_teams.py
```

**Structure Decision**: Follow the event log instead of hooking into `Engine`, so the workflow stays
unaware of Teams.

## Complexity Tracking

None.
