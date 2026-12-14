"""Microsoft Teams notifications: two cards per build (task started when the build is created, task completed when
the pull request is raised) posted to one channel
through a Teams Workflows webhook ("Send webhook alerts to a channel").

Teams only receives notifications. Discussion, suggestions, approvals and rejections happen in Build Room.
The event log is read the same way the dashboard reads it, so the workflow engine does not depend on Teams.
"""

from __future__ import annotations

import logging
import re
import ssl
import time
from collections.abc import Callable
from typing import Any

import httpx

from .config import Settings
from .http_client import post_with_retries
from .store import Store

log = logging.getLogger("buildroom.teams")
# httpx logs full request URLs at INFO, which would leak the webhook URL's signature.
logging.getLogger("httpx").setLevel(logging.WARNING)

MAX_ATTEMPTS = 3
ACTOR = "teams"


class TeamsError(Exception):
    pass


def _http_client() -> httpx.Client:
    """Use the OS certificate store so corporate TLS inspection (e.g. Zscaler) is trusted."""
    try:
        import truststore

        return httpx.Client(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    except ImportError:
        return httpx.Client()


class WebhookClient:
    def __init__(self, url: str, http: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep):
        self.url = url
        self.http = http or _http_client()
        self.sleep = sleep

    def send(self, card: dict[str, Any]) -> None:
        try:
            res = post_with_retries(self.http, self.url, json=card, timeout=15, attempts=MAX_ATTEMPTS, deadline=40,
                                    max_delay=5, sleep=self.sleep)
        except httpx.HTTPError as e:
            # Never include the URL: it is the secret that allows posting.
            raise TeamsError(f"Network error talking to Teams ({type(e).__name__}).") from None
        if res.status_code >= 400:
            raise TeamsError(f"Teams rejected the card (HTTP {res.status_code}).")

    def close(self) -> None:
        self.http.close()


class TeamsNotifications:
    """Sends two cards per build, each once: task started (build created) and task completed (pull request raised).
    Failed cards are retried on the next ticks, up to MAX_ATTEMPTS."""

    def __init__(self, store: Store, client: WebhookClient, public_url: str):
        self.store = store
        self.client = client
        self.public_url = public_url
        # Resume after the last Teams action; on first enable, start from now (no backfill of old builds).
        self._cursor = store.last_event_id("teams_") or store.last_event_id()
        self._retry: dict[int, tuple[dict[str, Any], int]] = {}
        self._handlers: dict[str, Callable[[dict[str, Any]], None]] = {
            "run_started": self._on_started,
            "pull_request_recorded": self._on_completed,
        }

    # ---- loop
    def tick(self) -> None:
        for event, attempts in list(self._retry.values()):
            self._handle(event, attempts)
        for event in self.store.events_after(self._cursor, limit=500):
            self._cursor = event["id"]
            if event["run_id"] and event["type"] in self._handlers:
                self._handle(event, 0)

    def _handle(self, event: dict[str, Any], previous_attempts: int) -> None:
        try:
            self._handlers[event["type"]](event)
            self._retry.pop(event["id"], None)
        except TeamsError as e:
            attempt = previous_attempts + 1
            gave_up = attempt >= MAX_ATTEMPTS
            self._log(event["run_id"], "teams_gave_up" if gave_up else "teams_failed",
                      {"source_event": event["id"], "action": event["type"], "error": str(e), "attempt": attempt})
            if gave_up:
                self._retry.pop(event["id"], None)
            else:
                self._retry[event["id"]] = (event, attempt)
            log.warning("Teams %s for run %s failed (attempt %s): %s", event["type"], event["run_id"], attempt, e)

    def _log(self, run_id: str, type: str, payload: dict[str, Any], key: str | None = None) -> None:
        self.store.log_event(type=type, run_id=run_id, actor=ACTOR, actor_kind="system", payload=payload,
                             idempotency_key=key)

    def _link(self, run_id: str) -> str:
        return f"{self.public_url}/#/builds/{run_id}"

    def _send(self, run_id: str, key: str, kind: str, card: dict[str, Any], source: int, **extra: Any) -> None:
        self.client.send(card)
        body = card["attachments"][0]["content"]["body"]
        # Title and subtitle are kept so the dashboard discussion can show the same notification.
        self._log(run_id, "teams_notified", {"kind": kind, "title": body[0]["text"], "subtitle": body[1]["text"],
                                             "source_event": source, **extra}, key)

    # ---- handlers
    def _on_started(self, event: dict[str, Any]) -> None:
        run_id = event["run_id"]
        key = f"teams:notify:started:{run_id}"
        if self.store.has_event(key):
            return
        run = self.store.get_run(run_id)
        card = _card(f"Task started: {run['title']}", "A new build has started in CollabDevSpace.",
                     [("Build", run_id), ("Builder", run["owner"]), ("Repository", run["repo_url"]), ("Branch", run["branch"])],
                     [], [("Open in CollabDevSpace", self._link(run_id))])
        self._send(run_id, key, "started", card, event["id"])

    def _on_completed(self, event: dict[str, Any]) -> None:
        run_id = event["run_id"]
        key = f"teams:notify:done:{run_id}"
        if self.store.has_event(key):
            return
        run = self.store.get_run(run_id)
        pr_url = event["payload"]["url"]
        card = _card(f"Task completed: {run['title']}", "The pull request has been raised.",
                     [("Build", run_id), ("Builder", run["owner"]), ("Branch", run["branch"]), ("Pull request", pr_url)],
                     [], [("Open pull request", pr_url), ("Open in CollabDevSpace", self._link(run_id))])
        self._send(run_id, key, "completed", card, event["id"], pull_request=pr_url)


# --------------------------------------------------------------------------- cards
def _facts(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    return {"type": "FactSet", "facts": [{"title": str(k), "value": str(v)} for k, v in pairs]}


def _card(title: str, subtitle: str, facts: list[tuple[str, str]], blocks: list[dict[str, Any]],
          actions: list[tuple[str, str]]) -> dict[str, Any]:
    """Message format accepted by the Teams Workflows webhook trigger."""
    body = [{"type": "TextBlock", "size": "Medium", "weight": "Bolder", "text": title, "wrap": True},
            {"type": "TextBlock", "text": subtitle, "wrap": True, "isSubtle": True},
            _facts(facts), *blocks,
            {"type": "ActionSet", "actions": [{"type": "Action.OpenUrl", "title": t, "url": u} for t, u in actions]}]
    return {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
        "content": {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "version": "1.4", "body": body}}]}


def build_notifications(store: Store, settings: Settings) -> TeamsNotifications | None:
    url = settings.teams_webhook_url
    if not url:
        return None
    if not re.match(r"^https://\S+$", url):
        raise ValueError("TEAMS_WEBHOOK_URL must be the plain https:// URL (no brackets, quotes or spaces).")
    return TeamsNotifications(store, WebhookClient(url), settings.public_url)
