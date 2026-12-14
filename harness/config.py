"""Runtime settings, read from environment variables."""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def _clean_url(value: str | None) -> str | None:
    """Pasting from chat tools often turns a URL into a markdown link: [text](https://...)."""
    if not value:
        return None
    value = value.strip().strip("'\"")
    link = re.search(r"\]\((https://[^)\s]+)\)", value)
    return link.group(1) if link else value


def _command(value: str | None) -> tuple[str, ...]:
    """A command line as a JSON array (recommended on Windows) or a shell-style string."""
    value = (value or "").strip()
    if not value:
        return ()
    if value.startswith("["):
        parts = json.loads(value)
        if not isinstance(parts, list) or not all(isinstance(p, str) and p for p in parts):
            raise ValueError("BUILDROOM_KG_COMMAND must be a JSON array of non-empty strings.")
        return tuple(parts)
    return tuple(shlex.split(value))


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    pipeline_file: Path
    public_url: str
    teams_webhook_url: str | None
    git_token: str | None
    llm_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    teams_poll_seconds: int = 15
    teams_channel_url: str | None = None
    signup_role: str = "builder"
    signup_domains: tuple[str, ...] = ()  # empty: any email domain may sign up
    # Repository Knowledge Graph MCP server (stdio), e.g. ["repo-kg-mcp"]. Empty = off: Repo Scout uses search.
    kg_command: tuple[str, ...] = ()
    kg_timeout_seconds: int = 120
    # Hosts whose branches the dashboard may list (stops the server calling arbitrary addresses).
    git_hosts: tuple[str, ...] = ("github.com",)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "buildroom.db"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    def secret_values(self) -> list[str]:
        """Values that must never appear in logs, events or check output."""
        return [v for v in (self.teams_webhook_url, self.git_token, self.llm_api_key) if v]


def load_settings() -> Settings:
    return Settings(
        data_dir=Path(os.getenv("BUILDROOM_DATA_DIR", ROOT_DIR / "data")).resolve(),
        pipeline_file=Path(os.getenv("BUILDROOM_PIPELINE", ROOT_DIR / "pipeline.yaml")).resolve(),
        public_url=os.getenv("BUILDROOM_PUBLIC_URL", "http://localhost:8080").rstrip("/"),
        teams_webhook_url=_clean_url(os.getenv("TEAMS_WEBHOOK_URL")),
        git_token=os.getenv("GITHUB_TOKEN") or None,
        llm_url=os.getenv("BUILDROOM_LLM_URL") or None,
        llm_api_key=os.getenv("BUILDROOM_LLM_API_KEY") or None,
        llm_model=os.getenv("BUILDROOM_LLM_MODEL") or "gpt-4o-mini",
        teams_poll_seconds=int(os.getenv("TEAMS_POLL_SECONDS") or 15),
        teams_channel_url=_https_only(_clean_url(os.getenv("TEAMS_CHANNEL_URL"))),
        signup_role=os.getenv("BUILDROOM_SIGNUP_ROLE") or "builder",
        signup_domains=tuple(d.strip().lower().lstrip("@") for d in
                             (os.getenv("BUILDROOM_SIGNUP_DOMAINS") or "").split(",") if d.strip()),
        kg_command=_command(os.getenv("BUILDROOM_KG_COMMAND")),
        kg_timeout_seconds=int(os.getenv("BUILDROOM_KG_TIMEOUT") or 120),
        git_hosts=tuple(h.strip().lower() for h in (os.getenv("BUILDROOM_GIT_HOSTS") or "github.com").split(",") if h.strip()),
    )


def _https_only(value: str | None) -> str | None:
    return value if value and value.startswith("https://") else None
