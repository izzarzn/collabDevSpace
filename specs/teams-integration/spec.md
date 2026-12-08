# Microsoft Teams milestone notifications
Branch: feature/teams-integration

## User story
As a team building a feature with Build Room, I want short milestone cards in our Teams channel, so that
everyone knows when a plan is ready or revised, when a review is done and when the task is complete, while
the discussion, suggestions and approvals stay in the Build Room discussion window.

## Flow and ownership
1. Landing page: prompt, Jira ticket, repositories (UI, Varun).
2. Harness reads the inputs and prepares the build (Chandan).
3. **Plan ready: "Task started" card (this work).**
4. Discussion window: teammates suggest, the builder accepts or rejects; an accepted suggestion rebuilds the
   plan (UI and harness, Varun and Chandan). **Every rebuilt plan: "Plan revised (vN)" card (this work).**
5. Review (Arjun / Sairam).
6. **Review done: "Review completed" card (this work).**
7. **Accepted review suggestion, review runs again: "Review revised (round N)" card (this work).**
8. **Pull request raised: "Task completed" card (this work).**

## Integration contract
- Cards are driven by the event log, so other workstreams only need to use the existing harness actions:
  a new plan reaches the plan gate (`approval_requested` for `gate_plan`), `review_passed` / `review_failed`,
  `pull_request_recorded`.
- An accepted suggestion is recorded with `request_change` (or a rejection comment at a gate); its text is
  shown on the next revised card.
- Every card sent is logged as `teams_notified` with `kind`, `title` and `subtitle`, so the discussion window
  can show the same notification.

## Acceptance criteria
- **AC-1**: When the first plan reaches the plan gate, one "Task started" card is posted with builder,
  branch, plan version and tasks, and a link to the build's discussion.
- **AC-2**: When a later plan version reaches the plan gate, one "Plan revised (vN)" card is posted with the
  accepted suggestion and the task changes since the previous version.
- **AC-3**: Each review round posts one card: "Review completed" first, then "Review revised (round N)",
  with the result, findings and the accepted suggestion if any.
- **AC-4**: When the pull request is recorded, one "Task completed" card is posted with the PR link.
- **AC-5**: If Teams fails, the build keeps running; each card is tried at most 3 times
  (`teams_failed`, then `teams_gave_up`) and the webhook URL never appears in logs, events or errors.

## Out of scope
- Discussion, suggestions, approve/reject inside Teams (they happen in the Build Room UI).
- A Teams channel per build (needs a Graph app registration; not required for this flow).

## Tasks
- **T1** (AC-5): Webhook client with the shared retry policy and the OS certificate store.
- **T2** (AC-1..AC-4): Notifier that follows the event log and sends each card once.
- **T3** (AC-5): Settings (`TEAMS_WEBHOOK_URL`, `TEAMS_POLL_SECONDS`), URL cleaning and secret masking.
- **T4** (AC-1..AC-5): Tests with a mocked webhook.
