"""Microsoft Teams notifications (Workflows webhook, Adaptive Card)."""

from __future__ import annotations

import logging

import httpx

from .store import Store

log = logging.getLogger("buildroom.notify")


class Notifier:
    def __init__(self, store: Store, webhook_url: str | None, public_url: str):
        self.store = store
        self.webhook_url = webhook_url
        self.public_url = public_url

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
        for _ in range(3):
            try:
                httpx.post(self.webhook_url, json=card, timeout=10).raise_for_status()
                error = None
                break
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
