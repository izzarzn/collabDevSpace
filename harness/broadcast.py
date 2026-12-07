"""In-process push for the live streams (Server-Sent Events).

Subscribers get a wake-up signal only, never a payload: on wake they re-read their source (SQLite events
after their own cursor, or the latest manifest). A slow client therefore buffers nothing and loses nothing.
The heartbeat doubles as a fallback poll, so writes from another process still show up within a heartbeat.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

from .policy import HarnessError

log = logging.getLogger("buildroom.broadcast")

EVENTS_TOPIC = "events"


def manifest_topic(run_id: str) -> str:
    return f"manifest:{run_id}"


def _set_all(wakes: list[asyncio.Event]) -> None:
    for wake in wakes:
        wake.set()


class TooManyStreams(HarnessError):
    pass


class Broadcaster:
    def __init__(self, max_streams_per_member: int = 5, heartbeat: float = 15.0):
        self.max_streams_per_member = max_streams_per_member
        self.heartbeat = heartbeat
        self._loop: asyncio.AbstractEventLoop | None = None
        self._topics: dict[str, set[asyncio.Event]] = {}
        self._streams: dict[str, int] = {}
        self._lock = threading.Lock()

    def bind(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def publish(self, topic: str) -> None:
        """Wake every subscriber of a topic. Safe to call from any thread."""
        loop = self._loop
        with self._lock:
            wakes = list(self._topics.get(topic, ()))
        if loop is None or not wakes:
            return
        try:
            loop.call_soon_threadsafe(_set_all, wakes)
        except RuntimeError:  # the loop is closed: the server is shutting down
            pass

    def subscribers(self) -> int:
        with self._lock:
            return sum(self._streams.values())

    def check_capacity(self, member: str) -> None:
        """Soft cap: checked before the response starts, counted once the stream is running."""
        with self._lock:
            if self._streams.get(member, 0) >= self.max_streams_per_member:
                raise TooManyStreams(f"Too many open live streams (limit {self.max_streams_per_member}). "
                                     "Close another tab and try again.")

    @contextmanager
    def subscription(self, topic: str, member: str) -> Iterator[asyncio.Event]:
        wake = asyncio.Event()
        with self._lock:
            self._topics.setdefault(topic, set()).add(wake)
            self._streams[member] = self._streams.get(member, 0) + 1
        try:
            yield wake
        finally:
            with self._lock:
                subs = self._topics.get(topic)
                if subs is not None:
                    subs.discard(wake)
                    if not subs:
                        del self._topics[topic]
                left = self._streams.get(member, 1) - 1
                if left > 0:
                    self._streams[member] = left
                else:
                    self._streams.pop(member, None)

    async def _wait(self, wake: asyncio.Event) -> bool:
        """False when the heartbeat elapsed without a wake-up."""
        try:
            await asyncio.wait_for(wake.wait(), self.heartbeat)
            return True
        except TimeoutError:
            return False

    async def event_stream(self, member: str, read_after: Callable[[int], Awaitable[list[dict[str, Any]]]],
                           after: int, disconnected: Callable[[], Awaitable[bool]],
                           limit: int = 200) -> AsyncIterator[str]:
        with self.subscription(EVENTS_TOPIC, member) as wake:
            last = after
            while not await disconnected():
                wake.clear()  # before reading, so a commit during the read wakes us again
                batch = await read_after(last)
                for event in batch:
                    last = event["id"]
                    yield f"id: {event['id']}\ndata: {json.dumps(event)}\n\n"
                if len(batch) >= limit:
                    continue
                if not await self._wait(wake):
                    yield ": keepalive\n\n"

    async def snapshot_stream(self, topic: str, member: str, read_snapshot: Callable[[], Awaitable[str | None]],
                              disconnected: Callable[[], Awaitable[bool]],
                              event_name: str = "manifest") -> AsyncIterator[str]:
        """Sends the current snapshot on connect, then only the latest one after each change."""
        with self.subscription(topic, member) as wake:
            last = None
            while not await disconnected():
                wake.clear()
                data = await read_snapshot()
                if data is not None and data != last:
                    last = data
                    yield f"event: {event_name}\ndata: {data}\n\n"
                if not await self._wait(wake):
                    yield ": keepalive\n\n"
