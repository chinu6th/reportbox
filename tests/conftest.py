"""Shared test fixtures.

Every test runs with logs and audit records redirected to a temporary folder and
with fresh config, logging and prompt caches.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

# the product ships with no active application; tests run against the Private Banking sample
# (set for the whole session too, so module-scoped fixtures that load the config see it)
os.environ.setdefault("RB__SETTINGS__ACTIVE_APP", "private_banking")


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    from src.config import reset_config
    from src.llm.prompts import reset_prompt_registry
    from src.observability import reset_logging

    monkeypatch.setenv("RB__SETTINGS__PATHS__LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("RB__SETTINGS__PATHS__AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("RB__SETTINGS__PATHS__EXPORTS_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("RB__SETTINGS__PATHS__REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("RB__SETTINGS__LOGGING__CONSOLE", "false")
    # the product ships with no active application; tests run against the Private Banking sample
    monkeypatch.setenv("RB__SETTINGS__ACTIVE_APP", "private_banking")
    reset_config()
    reset_logging()
    reset_prompt_registry()
    yield
    reset_config()
    reset_logging()
    reset_prompt_registry()


@pytest.fixture
def config_dir(tmp_path, monkeypatch) -> Path:
    """A private copy of config/ that a test may edit."""
    from src.config import reset_config

    target = tmp_path / "config"
    shutil.copytree(ROOT / "config", target)
    (target / "active_app.local").unlink(missing_ok=True)  # not the developer's own choice of application
    monkeypatch.setenv("RB_CONFIG_DIR", str(target))
    reset_config()
    return target


@pytest.fixture
def edit_yaml() -> Callable[[Path, Callable[[dict], Any]], None]:
    def _edit(path: Path, mutate: Callable[[dict], Any]) -> None:
        from src.config import reset_config

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        mutate(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        reset_config()

    return _edit


def read_jsonl(path: Path) -> list[dict]:
    import json

    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def log_lines(tmp_path) -> Callable[[], list[dict]]:
    return lambda: read_jsonl(tmp_path / "logs" / "reportbox.jsonl")
