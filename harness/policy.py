"""Access control, tokens and secret masking."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .pipeline import Pipeline
from .store import Store


class HarnessError(Exception):
    """A rule of the harness was not met. The message tells the caller what to do."""


class PermissionDenied(HarnessError):
    pass


class AccountExists(HarnessError):
    pass


@dataclass(frozen=True)
class Member:
    name: str
    role: str
    permissions: frozenset[str]
    kind: str  # "human" (web UI session) or "agent" (MCP token)

    @property
    def actor(self) -> str:
        return self.name if self.kind == "human" else f"agent:{self.name}"

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


SESSION_HOURS = 12
MIN_PASSWORD_LENGTH = 12
EMAIL_PATTERN = r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not re.match(EMAIL_PATTERN, email):
        raise HarnessError("Enter a valid email address.")
    return email


def check_password_strength(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise HarnessError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > 256:
        raise HarnessError("Password is too long.")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)
    b64 = base64.b64encode
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${b64(salt).decode()}${b64(digest).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        scheme, n, r, p, salt, digest = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), dklen=len(expected),
                                n=int(n), r=int(r), p=int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Checked when the email is unknown, so a wrong email takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def login(store: Store, email: str, password: str) -> tuple[str, str, dict] | None:
    """Returns (session token, expires_at, member row) or None. The token is shown once; only its hash is kept."""
    try:
        email = normalize_email(email)
    except HarnessError:
        return None
    row = store.member_by_email(email)
    stored = row["password_hash"] if row and row["password_hash"] else None
    if not verify_password(password, stored or _DUMMY_HASH) or stored is None:
        return None
    token, expires_at = _new_session(store, row["name"])
    return token, expires_at, row


def _new_session(store: Store, name: str) -> tuple[str, str]:
    token = new_token("brs")
    expires_at = (datetime.now(UTC) + timedelta(hours=SESSION_HOURS)).isoformat(timespec="milliseconds")
    store.create_session(hash_token(token), name, expires_at)
    return token, expires_at


def sign_up(store: Store, email: str, password: str, role: str,
            allowed_domains: Iterable[str] = ()) -> dict[str, str]:
    """Create an account and sign it in. The session and agent tokens are shown once; only hashes are kept."""
    email = normalize_email(email)
    domains = tuple(allowed_domains)
    if domains and email.rsplit("@", 1)[1] not in domains:
        raise HarnessError(f"Sign-up is limited to {', '.join('@' + d for d in domains)} addresses.")
    check_password_strength(password)
    if store.member_by_email(email):
        raise AccountExists("An account with this email already exists. Sign in instead.")
    base = re.sub(r"[^a-z0-9._-]", "", email.split("@", 1)[0])[:32] or "member"
    taken = {m["name"] for m in store.list_members()}
    name = next(n for n in (base if i == 1 else f"{base}-{i}" for i in range(1, 10_000)) if n not in taken)
    agent_token = new_token("bra")
    if not store.create_member(name, role, email, hash_password(password), hash_token(agent_token)):
        raise AccountExists("An account with this email already exists. Sign in instead.")
    token, expires_at = _new_session(store, name)
    return {"token": token, "expires_at": expires_at, "name": name, "role": role, "agent_token": agent_token}


def bearer_token(authorization: str | None) -> str | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return authorization[7:].strip() or None


def authenticate(store: Store, pipeline: Pipeline, authorization: str | None, kind: str) -> Member | None:
    """Resolve a "Bearer <token>" header. Human login sessions only work for the web API,
    agent tokens only work for MCP, so an agent can never act as a human approver."""
    token = bearer_token(authorization)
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
    re.compile(r"(?i)\b(br[has])_[A-Za-z0-9\-_]{20,}"),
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
