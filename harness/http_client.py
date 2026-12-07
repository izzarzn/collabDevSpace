"""Shared outbound HTTP retry policy.

Only failures the server cannot have acted on (connection never made) or that it explicitly asked us to
retry (429/502/503/504) are retried. A read timeout on a POST is never retried: the request may already
have been processed, which would bill an LLM call twice or post a Teams message twice.
"""

from __future__ import annotations

import email.utils
import logging
import math
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from .metrics import METRICS

log = logging.getLogger("buildroom.http")

RETRY_STATUSES = frozenset({429, 502, 503, 504})
SAFE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)


def retry_after_seconds(value: str | None, cap: float) -> float | None:
    """Retry-After as seconds (delta or HTTP date), capped so a server cannot park a worker for hours."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(max(seconds, 0.0), cap)


def backoff(attempt: int, cap: float, base: float = 0.5) -> float:
    """Exponential backoff with full jitter."""
    return random.uniform(0, min(cap, base * 2 ** (attempt - 1)))


def post_with_retries(client: httpx.Client, url: str, *, timeout: float, attempts: int, deadline: float,
                      max_delay: float, sleep: Callable[[float], None] = time.sleep, **kwargs: Any) -> httpx.Response:
    """POST within an overall deadline. Returns the final response (the caller checks its status) or raises
    the final transport error."""
    ends = time.monotonic() + deadline
    for attempt in range(1, attempts + 1):
        remaining = ends - time.monotonic()
        if remaining <= 0:
            raise httpx.TimeoutException("Retry deadline exceeded.")
        try:
            response = client.post(url, timeout=min(timeout, remaining), **kwargs)
        except SAFE_ERRORS as e:
            if attempt == attempts:
                raise
            delay, reason, error = backoff(attempt, max_delay), type(e).__name__, e
        else:
            if response.status_code not in RETRY_STATUSES or attempt == attempts:
                return response
            delay = retry_after_seconds(response.headers.get("Retry-After"), max_delay)
            if delay is None:
                delay = backoff(attempt, max_delay)
            reason, error = f"HTTP {response.status_code}", None
        if time.monotonic() + delay >= ends:
            log.warning("Not retrying %s: the next attempt would pass the deadline.", reason)
            if error is not None:
                raise error
            return response
        log.warning("Retrying after %s (attempt %d of %d, waiting %.1fs).", reason, attempt + 1, attempts, delay)
        METRICS.incr("http.retries")
        sleep(delay)
    raise AssertionError("unreachable")
