"""SQLite storage: an append-only event log (the "diary") plus current-state tables.

Every state change is written in the same transaction as the event that describes it,
so the dashboard/Channel can rebuild everything from the event log.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("buildroom.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    email TEXT,
    password_hash TEXT,
    agent_token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    member TEXT NOT NULL REFERENCES members(name) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    idea TEXT NOT NULL,
    repo_url TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    branch TEXT NOT NULL,
    owner TEXT NOT NULL,
    status TEXT NOT NULL,
    current_stage TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id),
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    comment TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    type TEXT NOT NULL,
    stage TEXT,
    actor TEXT NOT NULL,
    actor_kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    idempotency_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_approvals_run ON approvals(run_id, status);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, db_path: Path | str):
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._migrate_members()
        self._lock = threading.RLock()
        # Optional function applied to every event payload (JSON text) before it is stored.
        self.masker: Callable[[str], str] | None = None
        self._commit_hooks: list[Callable[[list[dict[str, Any]]], None]] = []
        self._pending: list[dict[str, Any]] = []

    def _migrate_members(self) -> None:
        """Older databases stored a human token per member; humans now sign in with email and password."""
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(members)")}
        if "human_token_hash" in columns:
            self._conn.executescript("""
                BEGIN;
                CREATE TABLE members_new (
                    name TEXT PRIMARY KEY,
                    role TEXT NOT NULL,
                    email TEXT,
                    password_hash TEXT,
                    agent_token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                INSERT INTO members_new (name, role, agent_token_hash, created_at)
                    SELECT name, role, agent_token_hash, created_at FROM members;
                DROP TABLE members;
                ALTER TABLE members_new RENAME TO members;
                COMMIT;
            """)
        self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_members_email ON members(email)")
        # The approver role was removed: builders approve their own gates.
        self._conn.execute("UPDATE members SET role = 'builder' WHERE role = 'approver'")

    def close(self) -> None:
        self._conn.close()

    def add_commit_hook(self, hook: Callable[[list[dict[str, Any]]], None]) -> None:
        """Called (in commit order, under the write lock) with the events of every committed transaction."""
        self._commit_hooks.append(hook)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Serialized write transaction."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            self._pending = []
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                self._pending = []
                raise
            else:
                self._conn.execute("COMMIT")
                committed, self._pending = self._pending, []
                for hook in self._commit_hooks if committed else []:
                    try:
                        hook(committed)
                    except Exception:  # the mirror is repaired later by sync_from_sqlite
                        log.exception("Commit hook failed")

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ---------------------------------------------------------------- events
    def append_event(
        self,
        conn: sqlite3.Connection,
        *,
        type: str,
        actor: str,
        actor_kind: str,
        run_id: str | None = None,
        stage: str | None = None,
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Append an event. Returns (event, created). With an idempotency key that was
        already used, the existing event is returned and nothing new is written."""
        if idempotency_key:
            row = conn.execute("SELECT * FROM events WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if row:
                return _event(row), False
        payload_text = json.dumps(payload or {})
        if self.masker:
            payload_text = self.masker(payload_text)
        cur = conn.execute(
            "INSERT INTO events (run_id, type, stage, actor, actor_kind, payload, created_at, idempotency_key)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, type, stage, actor, actor_kind, payload_text, now(), idempotency_key),
        )
        row = conn.execute("SELECT * FROM events WHERE id = ?", (cur.lastrowid,)).fetchone()
        event = _event(row)
        self._pending.append(event)
        return event, True

    def log_event(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        with self.tx() as conn:
            return self.append_event(conn, **kwargs)

    def has_event(self, idempotency_key: str) -> bool:
        return bool(self._query("SELECT 1 FROM events WHERE idempotency_key = ?", (idempotency_key,)))

    def find_events(self, type: str, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id:
            rows = self._query("SELECT * FROM events WHERE type = ? AND run_id = ? ORDER BY id", (type, run_id))
        else:
            rows = self._query("SELECT * FROM events WHERE type = ? ORDER BY id", (type,))
        return [_event(r) for r in rows]

    def last_event_id(self, type_prefix: str = "") -> int:
        rows = self._query("SELECT MAX(id) FROM events WHERE type LIKE ?", (f"{type_prefix}%",))
        return int(rows[0][0] or 0)

    def events_after(self, after_id: int, run_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if run_id:
            rows = self._query(
                "SELECT * FROM events WHERE id > ? AND run_id = ? ORDER BY id LIMIT ?", (after_id, run_id, limit)
            )
        else:
            rows = self._query("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (after_id, limit))
        return [_event(r) for r in rows]

    def run_events(self, run_id: str) -> list[dict[str, Any]]:
        return [_event(r) for r in self._query("SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,))]

    def run_event_stats(self, run_id: str) -> tuple[int, int]:
        """(event count, highest event id) of a run."""
        row = self._query("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM events WHERE run_id = ?", (run_id,))[0]
        return int(row[0]), int(row[1])

    # ------------------------------------------------------------------ runs
    def insert_run(self, conn: sqlite3.Connection, run: dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO runs (id, title, idea, repo_url, base_branch, branch, owner, status, current_stage, data,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run["id"], run["title"], run["idea"], run["repo_url"], run["base_branch"], run["branch"],
                run["owner"], run["status"], run["current_stage"], json.dumps(run["data"]), now(), now(),
            ),
        )

    def update_run(self, conn: sqlite3.Connection, run: dict[str, Any]) -> None:
        conn.execute(
            "UPDATE runs SET status = ?, current_stage = ?, data = ?, updated_at = ? WHERE id = ?",
            (run["status"], run["current_stage"], json.dumps(run["data"]), now(), run["id"]),
        )

    def get_run(self, run_id: str, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        if conn is not None:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        else:
            rows = self._query("SELECT * FROM runs WHERE id = ?", (run_id,))
            row = rows[0] if rows else None
        return _run(row) if row else None

    def list_runs(self, limit: int = 100, owner: str | None = None) -> list[dict[str, Any]]:
        if owner is None:
            rows = self._query("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))
        else:
            rows = self._query("SELECT * FROM runs WHERE owner = ? ORDER BY created_at DESC LIMIT ?", (owner, limit))
        return [_run(r) for r in rows]

    def owner_runs_in_status(self, owner: str, statuses: tuple[str, ...], limit: int = 500) -> list[dict[str, Any]]:
        """Oldest first, so a watcher works through its backlog in start order."""
        marks = ", ".join("?" * len(statuses))
        rows = self._query(
            f"SELECT * FROM runs WHERE owner = ? AND status IN ({marks}) ORDER BY created_at, rowid LIMIT ?",
            (owner, *statuses, limit),
        )
        return [_run(r) for r in rows]

    def run_ids_in_status(self, status: str, limit: int = 500) -> list[str]:
        rows = self._query("SELECT id FROM runs WHERE status = ? ORDER BY created_at, rowid LIMIT ?", (status, limit))
        return [r["id"] for r in rows]

    # ------------------------------------------------------------- approvals
    def insert_approval(self, conn: sqlite3.Connection, run_id: str, stage: str) -> int:
        cur = conn.execute(
            "INSERT INTO approvals (run_id, stage, status, requested_at) VALUES (?, ?, 'pending', ?)",
            (run_id, stage, now()),
        )
        return int(cur.lastrowid)

    def decide_approval(
        self, conn: sqlite3.Connection, approval_id: int, status: str, decided_by: str, comment: str | None
    ) -> None:
        conn.execute(
            "UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?, comment = ? WHERE id = ?",
            (status, decided_by, now(), comment, approval_id),
        )

    def get_approval(self, approval_id: int, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        sql, params = "SELECT * FROM approvals WHERE id = ?", (approval_id,)
        row = conn.execute(sql, params).fetchone() if conn is not None else next(iter(self._query(sql, params)), None)
        return dict(row) if row else None

    def approvals_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query("SELECT * FROM approvals WHERE run_id = ? ORDER BY id", (run_id,))]

    def pending_approval(self, run_id: str, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM approvals WHERE run_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1"
        row = conn.execute(sql, (run_id,)).fetchone() if conn is not None else next(
            iter(self._query(sql, (run_id,))), None
        )
        return dict(row) if row else None

    # --------------------------------------------------------------- members
    def upsert_member(self, name: str, role: str, agent_token_hash: str, email: str | None = None,
                      password_hash: str | None = None) -> None:
        """Email and password are kept when not given, so re-issuing an agent token keeps the login."""
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO members (name, role, email, password_hash, agent_token_hash, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET role = excluded.role,"
                " email = COALESCE(excluded.email, members.email),"
                " password_hash = COALESCE(excluded.password_hash, members.password_hash),"
                " agent_token_hash = excluded.agent_token_hash",
                (name, role, email, password_hash, agent_token_hash, now()),
            )
            if password_hash is not None:
                conn.execute("DELETE FROM sessions WHERE member = ?", (name,))

    def create_member(self, name: str, role: str, email: str, password_hash: str, agent_token_hash: str) -> bool:
        """False when the name or email is already taken."""
        try:
            with self.tx() as conn:
                conn.execute(
                    "INSERT INTO members (name, role, email, password_hash, agent_token_hash, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)", (name, role, email, password_hash, agent_token_hash, now()))
        except sqlite3.IntegrityError:
            return False
        return True

    def set_password(self, name: str, password_hash: str) -> bool:
        """Also signs the member out everywhere."""
        with self.tx() as conn:
            changed = conn.execute("UPDATE members SET password_hash = ? WHERE name = ?",
                                   (password_hash, name)).rowcount > 0
            conn.execute("DELETE FROM sessions WHERE member = ?", (name,))
            return changed

    def member_by_email(self, email: str) -> dict[str, Any] | None:
        rows = self._query("SELECT name, role, password_hash FROM members WHERE email = ?", (email,))
        return dict(rows[0]) if rows else None

    def member_by_token_hash(self, token_hash: str, kind: str) -> dict[str, Any] | None:
        """Humans use a login session, agents use their MCP token."""
        if kind == "human":
            rows = self._query(
                "SELECT m.name, m.role FROM sessions s JOIN members m ON m.name = s.member"
                " WHERE s.token_hash = ? AND s.expires_at > ?", (token_hash, now()))
        else:
            rows = self._query("SELECT name, role FROM members WHERE agent_token_hash = ?", (token_hash,))
        return dict(rows[0]) if rows else None

    def create_session(self, token_hash: str, member: str, expires_at: str) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
            conn.execute("INSERT INTO sessions (token_hash, member, created_at, expires_at) VALUES (?, ?, ?, ?)",
                         (token_hash, member, now(), expires_at))

    def delete_session(self, token_hash: str) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def list_members(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query("SELECT name, role, email, created_at FROM members ORDER BY name")]

    def remove_member(self, name: str) -> bool:
        with self.tx() as conn:
            return conn.execute("DELETE FROM members WHERE name = ?", (name,)).rowcount > 0


def _event(row: sqlite3.Row) -> dict[str, Any]:
    event = dict(row)
    event["payload"] = json.loads(event["payload"])
    return event


def _run(row: sqlite3.Row) -> dict[str, Any]:
    run = dict(row)
    run["data"] = json.loads(run["data"])
    return run
