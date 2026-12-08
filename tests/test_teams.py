from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_workflow import ANALYSIS_OK, PASS, REVIEW_OK, start, to_gate_plan

from harness.api import create_app
from harness.config import load_settings
from harness.scope import AcceptanceCriterion, Task
from harness.teams import TeamsError, TeamsNotifications, WebhookClient

SECRET_URL = "https://prod-01.westus.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?sig=SECRET"
FINDING = "Divide by zero is not tested"


def webhook(engine, responses: list[int] | None = None):
    sent: list[dict] = []
    queue = list(responses or [])

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(queue.pop(0) if queue else 202)

    client = WebhookClient(SECRET_URL, http=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda _: None)
    return TeamsNotifications(engine.store, client, "http://localhost:8080"), sent


def titles(sent):
    return [p["attachments"][0]["content"]["body"][0]["text"] for p in sent]


def build_and_review(engine, agent, run_id, findings=()):
    engine.advance(agent, run_id, "build")
    engine.record_checks(agent, run_id, "def5678", PASS)
    engine.advance(agent, run_id, "quality")
    ok = dict(REVIEW_OK, acceptance_criteria_tested=not findings)
    engine.submit_review(agent, run_id, ok, list(findings))


def test_milestone_cards_follow_the_build_and_suggestions(engine, people):
    notes, sent = webhook(engine)
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    notes.tick()
    notes.tick()
    assert titles(sent) == ["Task started: Leave balance widget"]  # spec gate sends nothing; no duplicates

    # A suggestion accepted by the builder in the discussion: the plan is rebuilt.
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "reject", "Add keyboard support")
    engine.submit_plan(agent, run_id, f"specs/{run_id}/plan.md", [
        Task(id="T1", title="Add balance API client", ac_ids=["AC-1"]),
        Task(id="T3", title="Keyboard support", ac_ids=["AC-1", "AC-2"]),
    ], f"specs/{run_id}/tasks.md", ANALYSIS_OK)
    engine.advance(agent, run_id, "plan")
    notes.tick()
    revised = json.dumps(sent[-1])
    assert titles(sent)[-1] == "Plan revised (v2): Leave balance widget"
    assert "Add keyboard support" in revised and "added T3" in revised and "removed T2" in revised

    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    build_and_review(engine, agent, run_id, [FINDING])
    notes.tick()
    assert titles(sent)[-1] == "Review completed: Leave balance widget" and FINDING in json.dumps(sent[-1])

    build_and_review(engine, agent, run_id)
    engine.advance(agent, run_id, "review")
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    notes.tick()
    assert titles(sent)[-2:] == ["Review revised (round 2): Leave balance widget", "Task completed: Leave balance widget"]
    assert "https://github.com/org/repo/pull/7" in json.dumps(sent[-1])

    logged = engine.store.find_events("teams_notified", run_id)
    assert [e["payload"]["kind"] for e in logged] == ["plan", "plan", "review", "review", "completed"]
    assert logged[0]["payload"]["title"] == "Task started: Leave balance widget"  # same text for the discussion UI


def test_change_request_from_discussion_produces_revised_plan_with_the_suggestion(engine, people):
    notes, sent = webhook(engine)
    agent = people["asha_agent"]
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.request_change(people["asha"], run_id, "Also show the leave balance for next year")
    engine.submit_spec(agent, run_id, f"specs/{run_id}/spec.md", [
        AcceptanceCriterion(id="AC-1", text="Balance is shown per leave type"),
        AcceptanceCriterion(id="AC-2", text="Zero balance shows a warning"),
    ])
    engine.advance(agent, run_id, "spec")
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    engine.submit_plan(agent, run_id, f"specs/{run_id}/plan.md", [
        Task(id="T1", title="Add balance API client", ac_ids=["AC-1"]),
        Task(id="T2", title="Render widget with warning", ac_ids=["AC-1", "AC-2"]),
    ], f"specs/{run_id}/tasks.md", ANALYSIS_OK)
    engine.advance(agent, run_id, "plan")
    notes.tick()
    assert titles(sent) == ["Task started: Leave balance widget", "Plan revised (v2): Leave balance widget"]
    assert "Also show the leave balance for next year" in json.dumps(sent[-1])


def test_outage_is_retried_then_given_up_without_blocking_or_leaking_the_url(engine, people):
    notes, sent = webhook(engine, [503] * 9)
    run_id = start(engine, people)
    to_gate_plan(engine, people, run_id)
    for _ in range(4):
        notes.tick()
    failures = engine.store.find_events("teams_failed", run_id) + engine.store.find_events("teams_gave_up", run_id)
    assert [e["type"] for e in failures] == ["teams_failed", "teams_failed", "teams_gave_up"]
    assert all("SECRET" not in json.dumps(e["payload"]) for e in failures)
    assert engine.store.get_run(run_id)["current_stage"] == "gate_plan"

    bad, _ = webhook(engine, [400])
    with pytest.raises(TeamsError) as error:
        bad.client.send({"type": "message"})
    assert "SECRET" not in str(error.value) and "logic.azure.com" not in str(error.value)


def test_webhook_url_is_cleaned_masked_and_turns_the_notifier_on(monkeypatch, settings):
    monkeypatch.setenv("TEAMS_WEBHOOK_URL", f"[https://prod-01.westus…]({SECRET_URL})")
    loaded = load_settings()
    assert loaded.teams_webhook_url == SECRET_URL and SECRET_URL in loaded.secret_values()

    with pytest.raises(ValueError, match="plain https"):
        create_app(replace(settings, teams_webhook_url="not a url"))
    assert create_app(settings).state.teams is None
    app = create_app(replace(settings, teams_webhook_url=SECRET_URL, teams_poll_seconds=3600))
    with TestClient(app):
        assert isinstance(app.state.teams, TeamsNotifications)
