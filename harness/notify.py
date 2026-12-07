"""Microsoft Teams notifications (Workflows webhook, Adaptive Card)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import httpx

from .http_client import post_with_retries
from .store import Store

log = logging.getLogger("buildroom.notify")


class Notifier:
    def __init__(self, store: Store, webhook_url: str | None, public_url: str, *,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep):
        self.store = store
        self.webhook_url = webhook_url
        self.public_url = public_url
        self._sleep = sleep
        self._client = httpx.Client(transport=transport) if webhook_url else None

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def notify(self, *, key: str, run_id: str, title: str, text: str) -> None:
        """Send once per key. Retries never produce duplicate messages."""
        if self.store.has_event(f"notify:{key}"):
            return
        link = f"{self.public_url}/#/runs/{run_id}"
        if not self.webhook_url:
            self.store.log_event(
                type="notification_skipped", run_id=run_id, actor="system", actor_kind="system",
                payload={"title": title, "reason": "TEAMS_WEBHOOK_URL not set"}, idempotency_key=f"notify:{key}",
            )
            return
        card = {
            "type": "message",
            "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "type": "AdaptiveCard", "version": "1.4",
                    "body": [
                        {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
                        {"type": "TextBlock", "text": text, "wrap": True},
                    ],
                    "actions": [{"type": "Action.OpenUrl", "title": "Open in Build Room", "url": link}],
                },
            }],
        }
        error = None
        try:
            # Runs inside API/MCP requests, so retries stay short.
            post_with_retries(self._client, self.webhook_url, json=card, timeout=10, attempts=2, deadline=12,
                              max_delay=0.5, sleep=self._sleep).raise_for_status()
        except httpx.HTTPError as e:
            error = type(e).__name__
        self.store.log_event(
            type="notification_sent" if error is None else "notification_failed",
            run_id=run_id, actor="system", actor_kind="system",
            payload={"title": title, **({"error": error} if error else {})},
            idempotency_key=f"notify:{key}" if error is None else None,
        )
        if error:
            log.warning("Teams notification failed for %s: %s", run_id, error)
