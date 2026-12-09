"""Small JSON file cache for results that only depend on their key (e.g. a confirmed feature context per repo,
base commit and idea). Entries are written atomically; a missing or unreadable entry is a cache miss."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from .metrics import METRICS

log = logging.getLogger("buildroom.cache")


class JsonCache:
    def __init__(self, directory: Path, kind: str) -> None:
        self.dir = directory / kind
        self.kind = kind

    def _path(self, *key: str) -> Path:
        return self.dir / (hashlib.sha256("\0".join(key).encode()).hexdigest()[:32] + ".json")

    def get(self, *key: str) -> Any | None:
        try:
            value = json.loads(self._path(*key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            METRICS.incr(f"cache.{self.kind}.miss")
            return None
        METRICS.incr(f"cache.{self.kind}.hit")
        return value

    def put(self, value: Any, *key: str) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(value, f)
            os.replace(tmp, self._path(*key))
        except OSError as e:  # a cache write must never fail the run
            log.warning("Could not write %s cache: %s", self.kind, e)
