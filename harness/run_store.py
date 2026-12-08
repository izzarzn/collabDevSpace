"""Per-run files kept outside the git workspaces: the raw event log, raw artifacts and rendered views.

    data/runs/<repo_slug>/<run_id>/
        raw/events.jsonl        one masked JSON event per line, stamped with SQLite's events.id as `seq`
        raw/artifacts/          patches, check logs, synthesis cache
        views/                  ui_manifest.json, dev_report.md, stakeholder_summary.md

Directories are 0700, files 0600, and every path segment is validated.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .metrics import METRICS
from .policy import HarnessError, mask_secrets
from .scope import validate_repo_path
from .store import Store

log = logging.getLogger("buildroom.run_store")

SAFE_SEGMENT = re.compile(r"^[a-zA-Z0-9_-]+$")
SAFE_FILE_PART = re.compile(r"^[A-Za-z0-9._-]+$")
VIEW_NAMES = ("ui_manifest.json", "dev_report.md", "stakeholder_summary.md")
SYNTHESIS_CACHE = "synthesis_cache.json"
EVENTS_FILE = "events.jsonl"
NEEDS_SYNC = ".needs_sync"  # left in raw/ when mirroring failed, so startup runs a full sync
DIR_MODE, FILE_MODE = 0o700, 0o600
_BINARY = getattr(os, "O_BINARY", 0)  # no newline translation on Windows

Listener = Callable[[str, int, str], None]


def validate_segment(value: Any, what: str) -> str:
    if not isinstance(value, str) or len(value) > 100 or not SAFE_SEGMENT.match(value):
        raise HarnessError(f"Invalid {what}.")
    return value


def validate_filename(filename: str) -> str:
    name = validate_repo_path(filename)
    parts = name.split("/")
    if len(name) > 200 or any(p in ("", ".") or not SAFE_FILE_PART.match(p) for p in parts) or name.endswith(".tmp"):
        raise HarnessError(f"'{filename}' is not a valid file name.")
    return name


def repo_slug(repo_url: str) -> str:
    """'https://github.com/org/repo.git' -> 'org-repo'."""
    trimmed = repo_url.strip().rstrip("/\\").removesuffix(".git")
    parts = [p for p in re.split(r"[\\/]+", trimmed) if p and not p.endswith(":")]
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", "-".join(parts[-2:])).strip("-")[:80]
    return slug or "repo"


def _mkdir(path: Path) -> None:
    if not path.is_dir():
        path.mkdir(mode=DIR_MODE, exist_ok=True)
        os.chmod(path, DIR_MODE)


def _inside(base: Path, name: str) -> Path:
    path = base / name
    # Lexical check: resolve() can disagree on Windows short names for paths that do not exist yet.
    root = os.path.abspath(base)
    if os.path.commonpath([os.path.abspath(path), root]) != root:
        raise HarnessError(f"'{name}' is outside the run folder.")
    return path


def _replace(src: Path, dst: Path) -> None:
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:  # Windows: a reader still has the target open
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def _read_bytes(path: Path) -> bytes | None:
    """File contents, or None when it does not exist."""
    for attempt in range(5):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except (PermissionError, IsADirectoryError):  # Windows: os.replace is swapping the file in right now
            if path.is_dir():
                return None
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))
    return None


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
        os.chmod(tmp, FILE_MODE)
        _replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _append_line(path: Path, line: bytes) -> None:
    existed = path.exists()
    if existed and path.stat().st_size:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":  # never glue a new event onto a half-written line
                line = b"\n" + line
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | _BINARY, FILE_MODE)
    try:
        view = memoryview(line)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)
    if not existed:
        os.chmod(path, FILE_MODE)


def _mask_obj(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return mask_secrets(value, secrets)
    if isinstance(value, dict):
        return {k: _mask_obj(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_obj(v, secrets) for v in value]
    return value


def _parse_lines(data: bytes, where: str) -> list[dict[str, Any]]:
    lines = data.split(b"\n")
    events: dict[int, dict[str, Any]] = {}
    for i, raw in enumerate(lines):
        if not raw.strip():
            continue
        try:
            event = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            if i == len(lines) - 1:
                log.warning("Ignoring truncated trailing line in %s (likely an interrupted write).", where)
            else:
                log.warning("Skipping malformed line %d in %s.", i + 1, where)
            continue
        seq = event.get("seq") if isinstance(event, dict) else None
        if isinstance(seq, int) and not isinstance(seq, bool) and seq not in events:
            events[seq] = event
    return [events[s] for s in sorted(events)]


def _last_line(f, size: int) -> bytes | None:
    """The last complete line of an open file, or None when it does not end with a newline."""
    window = 64 * 1024
    while True:
        start = max(size - window, 0)
        f.seek(start)
        data = f.read(size - start)
        if not data.endswith(b"\n"):
            return None
        cut = data.rfind(b"\n", 0, len(data) - 1)
        if cut >= 0 or start == 0:
            return data[cut + 1:]
        window *= 4


class _EventCache:
    __slots__ = ("offset", "by_seq", "ordered", "max_seq")

    def __init__(self) -> None:
        self.offset = 0  # always just after a newline
        self.by_seq: dict[int, dict[str, Any]] = {}
        self.ordered: list[dict[str, Any]] | None = []
        self.max_seq = 0


class RunStore:
    def __init__(self, root: Path | str, store: Store | None = None, known_secrets: Iterable[str] = (), *,
                 max_cached_runs: int = 64, max_cached_events: int = 200_000):
        self.root = Path(root)
        self.store = store
        self.known_secrets = [s for s in known_secrets if s]
        self.max_cached_runs = max_cached_runs
        self.max_cached_events = max_cached_events
        self._slugs: dict[str, str] = {}
        self._locks: dict[str, threading.Lock] = {}  # never evicted: dropping a held lock would allow two writers
        self._guard = threading.Lock()
        self._listeners: list[Listener] = []
        self._caches: OrderedDict[str, _EventCache] = OrderedDict()
        self._cached_events = 0

    # ------------------------------------------------------------- layout
    def subscribe(self, listener: Listener) -> None:
        """listener(run_id, seq, event_type) is called after every append. It must not block."""
        self._listeners.append(listener)

    def _lock(self, run_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(run_id, threading.Lock())

    def run_dir(self, run_id: str) -> Path:
        run_id = validate_segment(run_id, "run_id")
        slug = self._slugs.get(run_id)
        if slug is None:
            run = self.store.get_run(run_id) if self.store else None
            if not run:
                raise HarnessError(f"Unknown run '{run_id}'.")
            slug = validate_segment(repo_slug(run["repo_url"]), "repo_slug")
            self._slugs[run_id] = slug
        return self.root / slug / run_id

    def _dir(self, run_id: str, *sub: str) -> Path:
        run_dir = self.run_dir(run_id)
        self.root.parent.mkdir(parents=True, exist_ok=True)
        path = self.root
        _mkdir(path)
        for part in (run_dir.parent.name, run_dir.name, *sub):
            path = path / part
            _mkdir(path)
        return path

    def view_path(self, run_id: str, name: str) -> Path:
        if validate_filename(name) not in VIEW_NAMES:
            raise HarnessError(f"Unknown view '{name}'. Use one of: {', '.join(VIEW_NAMES)}.")
        return self.run_dir(run_id) / "views" / name

    def artifact_path(self, run_id: str, filename: str) -> Path:
        return _inside(self.run_dir(run_id) / "raw" / "artifacts", validate_filename(filename))

    # ------------------------------------------------------------- events
    def _encode(self, seq: int, event: dict[str, Any]) -> bytes:
        record = {k: v for k, v in event.items() if k != "idempotency_key"}
        record["seq"] = seq
        record = _mask_obj(record, self.known_secrets)
        return (json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")

    def append_event(self, run_id: str, seq: int, event: dict[str, Any]) -> None:
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            raise HarnessError("seq must be a positive integer.")
        path = self._dir(run_id, "raw") / EVENTS_FILE
        line = self._encode(seq, event)
        with self._lock(run_id):
            _append_line(path, line)
        for listener in self._listeners:
            try:
                listener(run_id, seq, str(event.get("type", "")))
            except Exception:
                log.exception("Projection listener failed for %s", run_id)

    def mirror(self, events: list[dict[str, Any]]) -> None:
        """Store commit hook: copy committed SQLite events into raw/events.jsonl."""
        for event in events:
            run_id = event.get("run_id")
            if not run_id:
                continue
            try:
                self.append_event(run_id, int(event["id"]), event)
            except Exception:
                log.exception("Could not mirror event %s of %s; sync_from_sqlite will backfill it", event.get("id"), run_id)
                METRICS.incr("run_store.mirror_failed")
                self._flag_needs_sync(run_id)

    def _flag_needs_sync(self, run_id: str) -> None:
        try:
            marker = self._dir(run_id, "raw") / NEEDS_SYNC
            if not marker.exists():
                _atomic_write(marker, "")
        except Exception:
            log.exception("Could not flag %s for a full sync", run_id)

    # --------------------------------------------------------- event cache
    def _cache_for(self, run_id: str) -> _EventCache:
        with self._guard:
            cache = self._caches.get(run_id)
            if cache is None:
                cache = self._caches[run_id] = _EventCache()
            self._caches.move_to_end(run_id)
            return cache

    def _cache_grew(self, run_id: str, cache: _EventCache, added: int) -> None:
        with self._guard:
            if self._caches.get(run_id) is not cache:  # invalidated or evicted while it was being read
                return
            self._cached_events += added
            while len(self._caches) > 1 and (len(self._caches) > self.max_cached_runs
                                             or self._cached_events > self.max_cached_events):
                _, oldest = self._caches.popitem(last=False)
                self._cached_events -= len(oldest.by_seq)

    def invalidate(self, run_id: str) -> None:
        """Drop the cached events of a run; the next read re-parses raw/events.jsonl."""
        with self._guard:
            cache = self._caches.pop(run_id, None)
            if cache is not None:
                self._cached_events -= len(cache.by_seq)

    def cache_stats(self) -> dict[str, int]:
        with self._guard:
            return {"runs": len(self._caches), "events": self._cached_events}

    def read_events(self, run_id: str) -> list[dict[str, Any]]:
        path = self.run_dir(run_id) / "raw" / EVENTS_FILE
        where = f"{run_id}/raw/{EVENTS_FILE}"
        tail = b""
        with self._lock(run_id):
            cache = self._cache_for(run_id)
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = 0
            if size < cache.offset:  # truncated or rewritten outside the harness
                self.invalidate(run_id)
                cache = self._cache_for(run_id)
            if size > cache.offset:
                with open(path, "rb") as f:
                    f.seek(cache.offset)
                    data = f.read(size - cache.offset)
                end = data.rfind(b"\n") + 1
                added = 0
                for event in _parse_lines(data[:end], where):
                    seq = event["seq"]
                    if cache.by_seq.setdefault(seq, event) is not event:
                        continue
                    added += 1
                    if cache.ordered is not None and seq > cache.max_seq:
                        cache.ordered.append(event)
                    else:
                        cache.ordered = None  # a backfill landed out of order
                    cache.max_seq = max(cache.max_seq, seq)
                cache.offset += end
                tail = data[end:]
                self._cache_grew(run_id, cache, added)
            if cache.ordered is None:
                cache.ordered = [cache.by_seq[s] for s in sorted(cache.by_seq)]
            events = list(cache.ordered)
            known = cache.by_seq.keys()
            # A line without its newline is never cached: it is either still being repaired or garbage.
            extra = [e for e in _parse_lines(tail, where) if e["seq"] not in known] if tail else []
        return sorted(events + extra, key=lambda e: e["seq"]) if extra else events

    def needs_sync(self, run_id: str) -> bool:
        """Cheap startup check: True when sync_from_sqlite has to run for this run."""
        if self.store is None:
            raise HarnessError("No database to sync from.")
        count, max_id = self.store.run_event_stats(run_id)
        raw = self.run_dir(run_id) / "raw"
        if (raw / NEEDS_SYNC).exists():
            return True
        with self._lock(run_id):
            try:
                f = open(raw / EVENTS_FILE, "rb")
            except FileNotFoundError:
                return count > 0
            with f:
                size = os.fstat(f.fileno()).st_size
                if size == 0:
                    return count > 0
                last = _last_line(f, size)
                try:
                    seq = json.loads(last.decode("utf-8")).get("seq") if last is not None else None
                except (ValueError, UnicodeDecodeError, AttributeError):
                    seq = None
                if isinstance(seq, bool) or not isinstance(seq, int) or seq > max_id:
                    return True
                # Backfills append out of order, so the last seq need not be the max: compare line counts.
                f.seek(0)
                lines = sum(block.count(b"\n") for block in iter(lambda: f.read(1 << 20), b""))
        return lines != count

    def sync_from_sqlite(self, run_id: str) -> int:
        """Backfill events that SQLite committed but the JSONL mirror lost (e.g. a crash between
        COMMIT and append). Returns the number of events added."""
        if self.store is None:
            raise HarnessError("No database to sync from.")
        path = self._dir(run_id, "raw") / EVENTS_FILE
        source = self.store.run_events(run_id)
        with self._lock(run_id):
            data = path.read_bytes() if path.exists() else b""
            end = data.rfind(b"\n") + 1
            if end < len(data):
                log.warning("Truncating %d bytes of a partial trailing line in %s/raw/%s.", len(data) - end, run_id,
                            EVENTS_FILE)
                with open(path, "r+b") as f:
                    f.truncate(end)
                data = data[:end]
            have = {e["seq"] for e in _parse_lines(data, f"{run_id}/raw/{EVENTS_FILE}")}
            missing = [e for e in source if e["id"] not in have]
            for event in missing:
                _append_line(path, self._encode(int(event["id"]), event))
            self.invalidate(run_id)
            (path.parent / NEEDS_SYNC).unlink(missing_ok=True)
        if missing:
            log.info("Backfilled %d event(s) for %s from SQLite.", len(missing), run_id)
        return len(missing)

    # ---------------------------------------------------- artifacts/views
    def write_artifact(self, run_id: str, filename: str, content: str) -> str:
        name = validate_filename(filename)
        base = self._dir(run_id, "raw", "artifacts")
        path = _inside(base, name)
        for parent in reversed(path.relative_to(base).parents[:-1]):
            _mkdir(base / parent)
        _atomic_write(path, mask_secrets(content, self.known_secrets))
        return name

    def write_view(self, run_id: str, filename: str, content: str) -> bool:
        """Write a view unless the file on disk already has this content. Returns True when written."""
        path = self.view_path(run_id, filename)
        text = mask_secrets(content, self.known_secrets)
        try:
            if _read_bytes(path) == text.encode("utf-8"):
                return False
        except OSError:
            pass
        self._dir(run_id, "views")
        _atomic_write(path, text)
        return True

    def read_view(self, run_id: str, name: str) -> str | None:
        data = _read_bytes(self.view_path(run_id, name))
        return None if data is None else data.decode("utf-8")

    def read_artifact(self, run_id: str, filename: str) -> str | None:
        data = _read_bytes(self.artifact_path(run_id, filename))
        return None if data is None else data.decode("utf-8", errors="replace")

    def write_attachment(self, run_id: str, filename: str, content: bytes) -> None:
        """User uploads live in raw/attachments; the engine has already validated and masked them."""
        base = self._dir(run_id, "raw", "attachments")
        path = _inside(base, validate_filename(filename))
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY, FILE_MODE)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            _replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def read_attachment(self, run_id: str, filename: str) -> bytes | None:
        return _read_bytes(_inside(self.run_dir(run_id) / "raw" / "attachments", validate_filename(filename)))

    def read_synthesis_cache(self, run_id: str) -> dict[str, Any] | None:
        try:
            text = self.read_artifact(run_id, SYNTHESIS_CACHE)
            cache = json.loads(text) if text else None
        except (OSError, ValueError):
            return None
        return cache if isinstance(cache, dict) else None
