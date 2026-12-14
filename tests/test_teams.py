from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_workflow import ANALYSIS_OK, PASS, REVIEW_OK, pass_preview_gate, pass_security, route, start, to_gate_plan

from harness.api import create_app
from harness.config import load_settings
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
    pass_security(engine, agent, run_id)
    engine.advance(agent, run_id, "quality")
    ok = dict(REVIEW_OK, acceptance_criteria_tested=not findings)
    engine.submit_review(agent, run_id, ok, list(findings))
    if findings:
        route(engine, agent, run_id, "code")


def test_task_started_on_new_build_and_task_completed_on_pull_request(engine, people):
    notes, sent = webhook(engine)
    agent = people["asha_agent"]
    run_id = start(engine, people)
    notes.tick()
    notes.tick()
    assert titles(sent) == ["Task started: Leave balance widget"]  # sent once, no duplicates
    assert f"/#/builds/{run_id}" in json.dumps(sent[0])

    # Plans, approvals and reviews send nothing.
    to_gate_plan(engine, people, run_id)
    engine.decide(people["asha"], engine.store.pending_approval(run_id)["id"], "approve")
    build_and_review(engine, agent, run_id, [FINDING])
    build_and_review(engine, agent, run_id)
    engine.advance(agent, run_id, "review")
    pass_preview_gate(engine, people, run_id)
    engine.record_pull_request(agent, run_id, "https://github.com/org/repo/pull/7", 7)
    notes.tick()
    notes.tick()
    assert titles(sent) == ["Task started: Leave balance widget", "Task completed: Leave balance widget"]
    assert "https://github.com/org/repo/pull/7" in json.dumps(sent[-1])

    logged = engine.store.find_events("teams_notified", run_id)
    assert [e["payload"]["kind"] for e in logged] == ["started", "completed"]
    assert logged[0]["payload"]["title"] == "Task started: Leave balance widget"  # same text for the discussion UI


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
