"""Minimal client for an OpenAI-compatible chat completions endpoint (optional)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlparse

import httpx

from .config import Settings
from .http_client import post_with_retries
from .metrics import METRICS

log = logging.getLogger("buildroom.llm")

_usage_sink: ContextVar[dict[str, int] | None] = ContextVar("buildroom_llm_usage", default=None)


@contextmanager
def track_usage() -> Iterator[dict[str, int]]:
    """Collect the token usage of every LLM call made inside this block (same thread/context)."""
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    token = _usage_sink.set(usage)
    try:
        yield usage
    finally:
        _usage_sink.reset(token)


def _record_usage(body: dict) -> None:
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}  # optional on some servers
    tokens = {k: usage.get(k) if isinstance(usage.get(k), int) else 0 for k in ("prompt_tokens", "completion_tokens")}
    for key, value in tokens.items():
        METRICS.incr(f"llm.{key}", value)
    sink = _usage_sink.get()
    if sink is not None:
        sink["calls"] += 1
        for key, value in tokens.items():
            sink[key] += value


class LLMClient:
    def __init__(self, url: str, api_key: str | None, model: str, timeout: float = 60.0, *,
                 deadline: float = 25.0, attempts: int = 3, max_retry_delay: float = 20.0,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep):
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.deadline = deadline  # stays under Projector.drain/shutdown (30s)
        self.attempts = attempts
        self.max_retry_delay = max_retry_delay
        self._sleep = sleep
        self._client = httpx.Client(transport=transport)  # pooled, shared by the synthesis threads

    def close(self) -> None:
        self._client.close()

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        METRICS.incr("llm.calls")
        try:
            with METRICS.timed("llm.request"):
                res = post_with_retries(
                    self._client, f"{self.url}/chat/completions", headers=headers, timeout=self.timeout,
                    attempts=self.attempts, deadline=self.deadline, max_delay=self.max_retry_delay, sleep=self._sleep,
                    json={"model": self.model, "temperature": 0, "max_tokens": max_tokens,
                          "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
                )
            res.raise_for_status()
            body = res.json()
            text = str(body["choices"][0]["message"]["content"] or "")
        except Exception:
            METRICS.incr("llm.errors")
            raise
        _record_usage(body)
        return text


def llm_from_settings(settings: Settings) -> LLMClient | None:
    if not settings.llm_url:
        return None
    parsed = urlparse(settings.llm_url)
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1"):
        log.warning("BUILDROOM_LLM_URL must use https (or localhost); report synthesis uses the template.")
        return None
    return LLMClient(settings.llm_url, settings.llm_api_key, settings.llm_model)
