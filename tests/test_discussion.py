from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from harness.api import create_app
from harness.policy import HarnessError, PermissionDenied
from harness.store import Store

ASHA = {"Authorization": "Bearer brh_asha"}
PRIYA = {"Authorization": "Bearer brh_priya"}


@pytest.fixture
def client(settings, seed_member):
    store = Store(settings.db_path)
    seed_member(store, "asha", "builder")
    seed_member(store, "priya", "builder")
    store.close()
    with TestClient(create_app(settings)) as c:
        yield c


def start(client, **extra) -> dict:
    body = {"title": "Leave widget", "idea": "Show the leave balance on the home page",
            "repos": [{"url": "https://github.com/org/repo", "branch": "main"}], "jira": ["DF-1234"],
            "links": [{"url": "https://confluence.example.com/page", "title": "Design"}], **extra}
    res = client.post("/api/runs", headers=ASHA, json=body)
    assert res.status_code == 201, res.text
    return res.json()


def test_start_run_from_ui_keeps_inputs_for_agents(client):
    run = start(client)
    assert run["owner"] == "asha" and run["jira"] == ["DF-1234"]
    view = client.get(f"/api/runs/{run['id']}", headers=PRIYA).json()
    assert view["run"]["repo_url"] == "https://github.com/org/repo"
    assert view["run"]["data"]["inputs"]["links"][0]["title"] == "Design"
    brief = client.app.state.engine.agent_view(run["id"])
    assert brief["context"]["inputs"]["jira"] == ["DF-1234"]


def test_target_repo_gets_the_branch_and_references_reach_the_agents(client):
    run = start(client, repos=[
        {"url": "https://github.com/org/shared-lib", "role": "reference"},
        {"url": "https://github.com/org/app", "branch": "develop", "role": "target"},
        {"url": "https://github.com/org/other", "role": "reference"},
    ])
    view = client.get(f"/api/runs/{run['id']}", headers=PRIYA).json()
    assert (view["run"]["repo_url"], view["run"]["base_branch"]) == ("https://github.com/org/app", "develop")
    assert [r["role"] for r in view["run"]["data"]["inputs"]["repos"]] == ["target", "reference", "reference"]
    refs = client.app.state.engine.agent_view(run["id"])["context"]
    assert "inputs" in refs  # intake still sees every repo with its role


@pytest.mark.parametrize("repos", [
    [{"url": "https://github.com/org/a", "role": "target"}, {"url": "https://github.com/org/b", "role": "target"}],
    [{"url": "https://github.com/org/a"}, {"url": "https://github.com/org/a", "role": "reference"}],
])
def test_start_run_needs_one_target_and_distinct_repos(client, repos):
    body = {"title": "Leave widget", "idea": "Show the leave balance", "repos": repos}
    assert client.post("/api/runs", headers=ASHA, json=body).status_code == 422


@pytest.mark.parametrize("bad", [
    {"repos": [{"url": "javascript:alert(1)"}]},
    {"repos": [{"url": "https://github.com/org/repo", "branch": "../main"}]},
    {"jira": ["not a key"]},
    {"links": [{"url": "http://insecure.example.com"}]},
    {"repos": []},
])
def test_start_run_rejects_unsafe_inputs(client, bad):
    body = {"title": "Leave widget", "idea": "Show the leave balance",
            "repos": [{"url": "https://github.com/org/repo"}], **bad}
    assert client.post("/api/runs", headers=ASHA, json=body).status_code == 422


def test_attachments_are_validated_masked_and_owner_only(client):
    run_id = start(client)["id"]
    url = f"/api/runs/{run_id}/attachments"
    text = b"Notes\ntoken ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"
    res = client.post(url, headers=ASHA, json={"name": "..\\notes.md", "content_base64": base64.b64encode(text).decode()})
    assert res.status_code == 201, res.text
    meta = res.json()
    assert meta["name"] == "01-notes.md"
    stored = client.get(f"{url}/{meta['name']}", headers=PRIYA)
    assert stored.headers["content-disposition"].startswith("attachment")
    assert b"ghp_" not in stored.content

    fake_pdf = base64.b64encode(b"not really a pdf").decode()
    assert client.post(url, headers=ASHA, json={"name": "spec.pdf", "content_base64": fake_pdf}).status_code == 400
    exe = base64.b64encode(b"MZ").decode()
    assert client.post(url, headers=ASHA, json={"name": "tool.exe", "content_base64": exe}).status_code == 400
    ok = base64.b64encode(b"hello").decode()
    assert client.post(url, headers=PRIYA, json={"name": "x.txt", "content_base64": ok}).status_code == 403


def test_only_the_owner_decides_and_approval_rebuilds_the_plan(client):
    run_id = start(client)["id"]
    base = f"/api/runs/{run_id}/discussion"
    comment = client.post(base, headers=PRIYA, json={"kind": "comment", "text": "Looks good"}).json()
    assert "status" not in comment
    suggestion = client.post(base, headers=PRIYA, json={"kind": "suggestion", "text": "Add a tooltip"}).json()
    assert suggestion["status"] == "proposed"

    decision = f"{base}/{suggestion['id']}/decision"
    assert client.post(decision, headers=PRIYA, json={"decision": "approved"}).status_code == 403
    assert client.post(f"{base}/{comment['id']}/decision", headers=ASHA, json={"decision": "approved"}).status_code == 400
    assert client.post(decision, headers=ASHA, json={"decision": "rejected"}).status_code == 400  # needs a reason

    assert client.post(decision, headers=ASHA, json={"decision": "in_progress"}).json()["item"]["status"] == "in_progress"
    res = client.post(decision, headers=ASHA, json={"decision": "approved"}).json()
    assert res["item"]["status"] == "approved" and res["current_stage"] == "intake"  # before spec: no triage needed
    view = client.get(f"/api/runs/{run_id}", headers=PRIYA).json()
    assert view["run"]["status"] == "active"
    assert "Add a tooltip" in view["run"]["data"]["change_requests"][0]["text"]
    assert client.post(decision, headers=ASHA, json={"decision": "rejected", "note": "x"}).status_code == 400

    runs = client.get("/api/runs", headers=PRIYA).json()
    assert runs[0]["comments"] == 2 and runs[0]["open_suggestions"] == 0
    types = [e["type"] for e in view["events"]]
    assert {"discussion_posted", "suggestion_decided", "change_requested"} <= set(types)


def test_owner_can_comment_but_not_suggest(client):
    run_id = start(client)["id"]
    base = f"/api/runs/{run_id}/discussion"
    assert client.post(base, headers=ASHA, json={"kind": "comment", "text": "Starting now"}).status_code == 201
    assert client.post(base, headers=ASHA, json={"kind": "suggestion", "text": "Add a tooltip"}).status_code == 403
    assert client.post(base, headers=PRIYA, json={"kind": "suggestion", "text": "Add a tooltip"}).status_code == 201


def test_agents_cannot_decide_suggestions(engine, people):
    run = engine.start_run(people["asha"], "Leave widget", "Show the leave balance", "https://github.com/org/repo")
    item = engine.post_discussion(people["priya"], run["id"], "suggestion", "Add a tooltip")
    with pytest.raises(PermissionDenied):
        engine.decide_suggestion(people["asha_agent"], run["id"], item["id"], "approved")
    with pytest.raises(HarnessError):
        engine.post_discussion(people["priya"], run["id"], "question", "?")


def test_settings_expose_teams_channel(client):
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/settings", headers=ASHA).json()["teams_channel_url"] is None
