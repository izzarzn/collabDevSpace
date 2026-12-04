from __future__ import annotations

from pathlib import Path

import pytest

from harness.config import ROOT_DIR, Settings
from harness.notify import Notifier
from harness.pipeline import load_pipeline
from harness.policy import Member
from harness.store import Store
from harness.workflow import Engine


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        pipeline_file=ROOT_DIR / "pipeline.yaml",
        public_url="http://localhost:8080",
        teams_webhook_url=None,
        git_token=None,
    )


@pytest.fixture
def engine(settings: Settings) -> Engine:
    pipeline = load_pipeline(settings.pipeline_file)
    store = Store(settings.db_path)
    return Engine(store, pipeline, settings, Notifier(store, None, settings.public_url))


def make_member(engine: Engine, name: str, role: str, kind: str = "human") -> Member:
    perms = engine.pipeline.permissions(role)
    if kind == "agent":
        perms -= {"approve_gate", "approve_release"}
    return Member(name=name, role=role, permissions=frozenset(perms), kind=kind)


@pytest.fixture
def people(engine: Engine) -> dict[str, Member]:
    return {
        "asha": make_member(engine, "asha", "builder"),
        "asha_agent": make_member(engine, "asha", "builder", "agent"),
        "priya": make_member(engine, "priya", "approver"),
        "raj": make_member(engine, "raj", "release_manager"),
        "vik": make_member(engine, "vik", "viewer"),
    }
