"""Access control, tokens and secret masking."""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass

from .pipeline import Pipeline
from .store import Store


class HarnessError(Exception):
    """A rule of the harness was not met. The message tells the caller what to do."""


class PermissionDenied(HarnessError):
    pass


@dataclass(frozen=True)
class Member:
    name: str
    role: str
    permissions: frozenset[str]
    kind: str  # "human" (web UI token) or "agent" (MCP token)

    @property
    def actor(self) -> str:
        return self.name if self.kind == "human" else f"agent:{self.name}"

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def authenticate(store: Store, pipeline: Pipeline, authorization: str | None, kind: str) -> Member | None:
    """Resolve a "Bearer <token>" header. Human tokens only work for the web API,
    agent tokens only work for MCP, so an agent can never act as a human approver."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization[7:].strip()
    if not token:
        return None
    row = store.member_by_token_hash(hash_token(token), kind)
    if not row:
        return None
    perms = pipeline.permissions(row["role"])
    if kind == "agent":
        # Agents act for their member but can never approve.
        perms = perms - {"approve_gate", "approve_release"}
    return Member(name=row["name"], role=row["role"], permissions=frozenset(perms), kind=kind)


_SECRET_PATTERNS = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]{20,}=*"),
    re.compile(r"(?i)\b(br[ha])_[A-Za-z0-9\-_]{20,}"),
    re.compile(r"https://[^\s\"']*webhook[^\s\"']*", re.IGNORECASE),
]


def mask_secrets(text: str, known_secrets: list[str] | None = None) -> str:
    for value in known_secrets or []:
        if value:
            text = text.replace(value, "***")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "***", text)
    return text


def mask_lines(lines: Iterable[str], known_secrets: list[str] | None, *, max_line_chars: int,
               max_total_chars: int) -> tuple[str, bool]:
    """Mask line by line with hard caps, so huge or minified output cannot stall the regexes.
    Returns (masked text, truncated)."""
    out: list[str] = []
    total = 0
    for line in lines:
        if len(line) > max_line_chars:
            line = line[:max_line_chars] + " [line truncated]\n"
        if total + len(line) > max_total_chars:
            out.append(f"\n[truncated: output exceeded {max_total_chars} characters]\n")
            return "".join(out), True
        out.append(mask_secrets(line, known_secrets))
        total += len(line)
    return "".join(out), False
