"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
import re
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

    @property
    def db_path(self) -> Path:
        return self.data_dir / "buildroom.db"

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
    )


def _https_only(value: str | None) -> str | None:
    return value if value and value.startswith("https://") else None
