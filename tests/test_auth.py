from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from harness.api import create_app
from harness.cli import main as cli_main
from harness.policy import hash_password, hash_token, verify_password
from harness.store import Store

PASSWORD = "correct horse battery"


@pytest.fixture
def client(settings):
    store = Store(settings.db_path)
    store.upsert_member("asha", "builder", hash_token("bra_asha"), "asha@example.com", hash_password(PASSWORD))
    store.upsert_member("nopw", "viewer", hash_token("bra_nopw"), "nopw@example.com")
    store.close()
    with TestClient(create_app(settings)) as c:
        yield c


def login(client, email, password):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_password_hash_round_trip():
    stored = hash_password(PASSWORD)
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert verify_password(PASSWORD, stored)
    assert not verify_password("wrong password!", stored)
    assert not verify_password(PASSWORD, None)
    assert not verify_password(PASSWORD, "garbage")


def test_email_login_session_and_logout(client):
    res = login(client, "  Asha@Example.com ", PASSWORD)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["name"] == "asha" and body["role"] == "builder"
    auth = {"Authorization": f"Bearer {body['token']}"}
    assert client.get("/api/me", headers=auth).json()["name"] == "asha"
    # A web session is not an agent token.
    mcp = client.post("/mcp", headers={**auth, "Accept": "application/json, text/event-stream"},
                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert mcp.status_code == 401
    assert client.post("/api/auth/logout", headers=auth).status_code == 204
    assert client.get("/api/me", headers=auth).status_code == 401


def test_login_rejects_bad_credentials_without_hinting(client):
    wrong = login(client, "asha@example.com", "not the password")
    unknown = login(client, "ghost@example.com", PASSWORD)
    no_password = login(client, "nopw@example.com", PASSWORD)
    assert wrong.status_code == unknown.status_code == no_password.status_code == 401
    assert wrong.json() == unknown.json() == no_password.json()
    assert login(client, "not-an-email", PASSWORD).status_code == 422
    # Agent tokens no longer open the web dashboard.
    assert client.get("/api/me", headers={"Authorization": "Bearer bra_asha"}).status_code == 401


def test_login_is_throttled_after_repeated_failures(client):
    for _ in range(5):
        assert login(client, "asha@example.com", "nope nope nope").status_code == 401
    assert login(client, "asha@example.com", PASSWORD).status_code == 429


def test_sign_up_then_sign_in_with_the_same_password(client):
    res = client.post("/api/auth/signup", json={"email": "New.Person@Example.com", "password": PASSWORD})
    assert res.status_code == 201, res.text
    account = res.json()
    assert account["name"] == "new.person" and account["role"] == "builder"
    assert account["agent_token"].startswith("bra_")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {account['token']}"}).status_code == 200
    again = login(client, "new.person@example.com", PASSWORD)
    assert again.status_code == 200 and again.json()["name"] == "new.person"
    assert login(client, "new.person@example.com", "wrong password here").status_code == 401


def test_sign_up_rejects_duplicates_and_weak_passwords(client):
    dup = client.post("/api/auth/signup", json={"email": "asha@example.com", "password": PASSWORD})
    assert dup.status_code == 409
    assert client.post("/api/auth/signup", json={"email": "x@example.com", "password": "short"}).status_code == 422
    # A second "asha" at another domain gets a unique member name.
    other = client.post("/api/auth/signup", json={"email": "asha@other.example", "password": PASSWORD}).json()
    assert other["name"] == "asha-2"


def test_sign_up_domain_restriction(settings):
    from dataclasses import replace
    with TestClient(create_app(replace(settings, signup_domains=("dayforce.com",)))) as c:
        assert c.get("/api/auth/options").json()["signup_domains"] == ["dayforce.com"]
        blocked = c.post("/api/auth/signup", json={"email": "a@gmail.com", "password": PASSWORD})
        assert blocked.status_code == 400 and "@dayforce.com" in blocked.json()["error"]
        assert c.post("/api/auth/signup", json={"email": "a@dayforce.com", "password": PASSWORD}).status_code == 201


def test_password_change_ends_sessions(settings):
    store = Store(settings.db_path)
    store.upsert_member("asha", "builder", hash_token("bra_asha"), "asha@example.com", hash_password(PASSWORD))
    store.create_session(hash_token("brs_old"), "asha", "9999-12-31T00:00:00.000+00:00")
    assert store.member_by_token_hash(hash_token("brs_old"), "human")
    store.set_password("asha", hash_password("another long password"))
    assert store.member_by_token_hash(hash_token("brs_old"), "human") is None
    store.close()


def test_old_token_database_is_migrated(settings):
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.execute("CREATE TABLE members (name TEXT PRIMARY KEY, role TEXT NOT NULL, human_token_hash TEXT NOT NULL"
                 " UNIQUE, agent_token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO members VALUES ('asha', 'builder', 'h1', ?, '2026-01-01')", (hash_token("bra_asha"),))
    conn.commit()
    conn.close()
    store = Store(settings.db_path)
    assert store.list_members()[0]["email"] is None
    assert store.member_by_token_hash(hash_token("bra_asha"), "agent")["name"] == "asha"
    store.close()


def test_removed_approver_role_is_migrated_to_builder(settings, seed_member):
    store = Store(settings.db_path)
    seed_member(store, "arjun", "approver")
    store.close()
    store = Store(settings.db_path)
    assert store.list_members()[0]["role"] == "builder"
    store.close()


def test_cli_add_member_requires_email_and_strong_password(settings, monkeypatch, capsys):
    monkeypatch.setenv("BUILDROOM_DATA_DIR", str(settings.data_dir))
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("short\n"))
    assert cli_main(["add-member", "asha", "--role", "builder", "--email", "asha@example.com",
                     "--password-stdin"]) == 2
    assert cli_main(["add-member", "asha", "--role", "builder", "--password-stdin"]) == 2
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(PASSWORD + "\n"))
    assert cli_main(["add-member", "asha", "--role", "builder", "--email", "Asha@Example.com",
                     "--password-stdin"]) == 0
    out = capsys.readouterr().out
    assert "asha@example.com" in out and "bra_" in out and PASSWORD not in out
