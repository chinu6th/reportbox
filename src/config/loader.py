"""Load, merge and validate ReportBox configuration.

Precedence (lowest to highest):
  config/settings.yaml, config/llm.yaml, config/databases.yaml
  -> config/apps/<app>.yaml (its optional ``llm:`` section is merged over llm.yaml)
  -> environment variables ``RB__<SECTION>__<KEY>[__<SUBKEY>...]``
     where SECTION is SETTINGS, LLM, DATABASES or APP.

``.env`` is loaded first, so secrets referenced by ``*_env`` keys are available.
The config folder can be moved with ``RB_CONFIG_DIR``.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import ValidationError

from ..observability.errors import CFG_APP_NOT_FOUND, CFG_APP_NOT_SET, ConfigError
from .schemas import ReportBoxConfig, Settings

ROOT = Path(__file__).resolve().parents[2]
ENV_PREFIX = "RB__"
SECTIONS = ("settings", "llm", "databases", "app")
LOCAL_APP_FILE = "active_app.local"   # this installation's chosen application (git-ignored)


def config_dir() -> Path:
    return Path(os.getenv("RB_CONFIG_DIR", str(ROOT / "config")))


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}", file=str(path))
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ConfigError(f"Config file {path.name} is not valid YAML: {error}", file=str(path)) from error
    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path.name} must contain a mapping at the top level", file=str(path))
    return data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def env_overrides() -> dict[str, Any]:
    """Collect ``RB__SECTION__KEY=value`` variables into a nested dict."""
    tree: dict[str, Any] = {}
    for name, raw in os.environ.items():
        if not name.upper().startswith(ENV_PREFIX):
            continue
        parts = [part.lower() for part in name[len(ENV_PREFIX):].split("__") if part]
        if len(parts) < 2 or parts[0] not in SECTIONS:
            raise ConfigError(
                f"Environment override {name} must look like RB__<SECTION>__<KEY> "
                f"with SECTION one of {[s.upper() for s in SECTIONS]}",
                variable=name,
            )
        node = tree
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = yaml.safe_load(raw) if raw != "" else None
    return tree


def _format_validation(error: ValidationError, app_id: str) -> str:
    files = {
        "settings": "config/settings.yaml",
        "llm": f"config/llm.yaml (or llm: in config/apps/{app_id}.yaml)",
        "databases": "config/databases.yaml",
        "app": f"config/apps/{app_id}.yaml",
    }
    lines = ["Configuration is invalid:"]
    for item in error.errors():
        location = [str(part) for part in item["loc"]]
        where = files.get(location[0], "config") if location else "config"
        key = ".".join(location[1:]) if len(location) > 1 else "(whole file)"
        lines.append(f"  - {where}: {key}: {item['msg']}")
    return "\n".join(lines)


def load_config(app: str | None = None) -> ReportBoxConfig:
    load_dotenv(ROOT / ".env", override=False)
    directory = config_dir()
    overrides = env_overrides()

    raw: dict[str, Any] = {
        "settings": _read_yaml(directory / "settings.yaml"),
        "llm": _read_yaml(directory / "llm.yaml"),
        "databases": _read_yaml(directory / "databases.yaml"),
    }
    app_id = (app or overrides.get("settings", {}).get("active_app") or saved_active_app()
              or raw["settings"].get("active_app"))
    if not app_id:
        raise ConfigError("No application is set up yet. Create or choose one on the studio Setup page "
                          "(streamlit run src/ui/app.py), or run: python -m src.tools.new_app",
                          code=CFG_APP_NOT_SET, available=list_apps())

    app_file = directory / "apps" / f"{app_id}.yaml"
    if not app_file.exists():
        available = sorted(p.stem for p in (directory / "apps").glob("*.yaml"))
        raise ConfigError(
            f"Application profile '{app_id}' not found; available: {available}",
            code=CFG_APP_NOT_FOUND,
            app_id=app_id,
        )
    raw["app"] = _read_yaml(app_file)
    if isinstance(raw["app"].get("llm"), dict):
        raw["llm"] = _deep_merge(raw["llm"], raw["app"]["llm"])

    raw = _deep_merge(raw, overrides)
    raw["settings"]["active_app"] = app_id

    try:
        return ReportBoxConfig(root=ROOT, **raw)
    except ValidationError as error:
        raise ConfigError(_format_validation(error, app_id), app_id=app_id) from None


def load_settings() -> Settings:
    """settings.yaml with its environment overrides, without loading an application: for what must work before
    any application is set up (sign-in on the Setup page)."""
    load_dotenv(ROOT / ".env", override=False)
    raw = _deep_merge(_read_yaml(config_dir() / "settings.yaml"), env_overrides().get("settings", {}))
    try:
        return Settings(**raw)
    except ValidationError as error:
        raise ConfigError(_format_validation(error, "-")) from None


def resolve_path(value: Path | str) -> Path:
    """A configured path, relative ones resolved from the project root."""
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


@lru_cache(maxsize=8)
def get_config(app: str | None = None) -> ReportBoxConfig:
    """Cached effective configuration. Call ``reset_config()`` after changing files or env."""
    return load_config(app)


def reset_config() -> None:
    get_config.cache_clear()


def list_apps() -> list[str]:
    """Application profiles available in config/apps/."""
    return sorted(p.stem for p in (config_dir() / "apps").glob("*.yaml"))


def set_active_app(app_id: str) -> ReportBoxConfig:
    """Switch this process (and child processes it starts, e.g. the MCP server) to another application.
    Callers must also drop objects built for the previous app (gateway, MCP client, retriever, prompts)."""
    config = load_config(app_id)  # validates before switching
    os.environ["RB__SETTINGS__ACTIVE_APP"] = app_id
    reset_config()
    return config


def _local_choice() -> Path:
    """This installation's chosen application: one line, git-ignored, so settings.yaml ships blank."""
    return config_dir() / LOCAL_APP_FILE


def saved_active_app() -> str:
    path = _local_choice()
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def is_active_choice(app_id: str) -> bool:
    """True when ``app_id`` is this installation's saved choice or is forced by RB__SETTINGS__ACTIVE_APP."""
    return saved_active_app() == app_id or os.environ.get("RB__SETTINGS__ACTIVE_APP") == app_id


def forget_active_app(app_id: str) -> None:
    """After ``app_id`` is deleted: no application is active (the studio then opens Setup)."""
    if saved_active_app() == app_id:
        _local_choice().write_text("", encoding="utf-8")
    if os.environ.get("RB__SETTINGS__ACTIVE_APP") == app_id:
        os.environ.pop("RB__SETTINGS__ACTIVE_APP")
    reset_config()


def path_setting(key: str, default: str) -> Path:
    """A folder from settings.yaml -> paths (with its RB__SETTINGS__PATHS__<KEY> override), resolved from the
    project root, read without loading an application, so a broken application can still be removed."""
    try:
        settings = yaml.safe_load((config_dir() / "settings.yaml").read_text(encoding="utf-8")) or {}
        value = (settings.get("paths") or {}).get(key) or default
    except (OSError, yaml.YAMLError):
        value = default
    path = Path(os.environ.get(f"RB__SETTINGS__PATHS__{key.upper()}", value))
    return path if path.is_absolute() else ROOT / path


def save_active_app(app_id: str) -> ReportBoxConfig:
    """Make ``app_id`` the application of this installation (saved in config/active_app.local),
    then switch to it in this process. Precedence: RB__SETTINGS__ACTIVE_APP, this file, settings.yaml."""
    config = load_config(app_id)  # validates before anything is written
    _local_choice().write_text(f"{app_id}\n", encoding="utf-8")
    return set_active_app(app_id)


def apply_tracing_env(config: ReportBoxConfig) -> None:
    """Expose LangSmith tracing settings to LangChain, which reads them from the environment."""
    tracing = config.settings.tracing
    if tracing.langsmith:
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_PROJECT"] = tracing.project


def child_process_env() -> dict[str, str]:
    """Environment for child processes we start (e.g. the MCP server), incl. RB__ overrides."""
    return dict(os.environ)


def secret_status(config: ReportBoxConfig) -> dict[str, bool]:
    """Which referenced secret variables are set (values are never returned)."""
    names = {p.api_key_env for p in config.llm.providers.values() if p.api_key_env}
    names |= {d.password_env for d in config.databases.values() if d.password_env}
    if config.settings.tracing.langsmith:
        names.add("LANGCHAIN_API_KEY")
    return {name: bool(os.getenv(name)) for name in sorted(names)}
