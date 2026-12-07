"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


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
        teams_webhook_url=os.getenv("TEAMS_WEBHOOK_URL") or None,
        git_token=os.getenv("GITHUB_TOKEN") or None,
        llm_url=os.getenv("BUILDROOM_LLM_URL") or None,
        llm_api_key=os.getenv("BUILDROOM_LLM_API_KEY") or None,
        llm_model=os.getenv("BUILDROOM_LLM_MODEL") or "gpt-4o-mini",
    )
