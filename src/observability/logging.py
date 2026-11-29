"""Structured JSON logging (P5).

Outputs
- ``logs/reportbox.jsonl``: every event (rotating file)
- ``logs/requests/<request_id>.jsonl``: one file per request, for case analysis
- stderr: short human-readable lines (optional)

Every JSON line has the same core keys: ts, level, env, app_id, request_id,
step, agent, logger, event, outcome, duration_ms, error_code, message.
Event-specific fields follow. Secrets are masked.
"""
from __future__ import annotations

import functools
import json
import logging
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, TypeVar

from . import context
from .errors import SYS_UNEXPECTED, ReportBoxError
from .events import Event
from .redact import redact

ROOT_LOGGER = "reportbox"
CORE_KEYS = (
    "ts", "level", "env", "app_id", "request_id", "step", "agent",
    "logger", "event", "outcome", "duration_ms", "error_code", "message",
)
_OUTCOME_LEVEL = {"ok": logging.INFO, "warn": logging.WARNING, "fail": logging.ERROR}
_state: dict[str, Any] = {"configured": False, "handlers": []}

F = TypeVar("F", bound=Callable[..., Any])


def _json_default(value: Any) -> str:
    return str(value)


class JsonFormatter(logging.Formatter):
    def __init__(self, env: str, default_app_id: str | None) -> None:
        super().__init__()
        self.env = env
        self.default_app_id = default_app_id

    def build(self, record: logging.LogRecord) -> dict[str, Any]:
        ctx = getattr(record, "rb_ctx", None) or context.current()
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "env": self.env,
            "app_id": ctx.get("app_id") or self.default_app_id,
            "request_id": ctx.get("request_id"),
            "step": ctx.get("step"),
            "agent": ctx.get("agent"),
            "logger": record.name,
            "event": getattr(record, "event", None),
            "outcome": getattr(record, "outcome", None),
            "duration_ms": getattr(record, "duration_ms", None),
            "error_code": getattr(record, "error_code", None),
            "message": record.getMessage(),
        }
        for key, value in redact(getattr(record, "fields", {}) or {}).items():
            if payload.get(key) is None:  # event fields may fill empty core keys (e.g. agent)
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return payload

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(self.build(record), default=_json_default, ensure_ascii=False)


class ConsoleFormatter(JsonFormatter):
    def format(self, record: logging.LogRecord) -> str:
        data = self.build(record)
        head = f"{data['ts'][11:19]} {data['level']:<7} [{data['request_id'] or '-'}]"
        parts = [head, data["step"] or "", data["event"] or "", data["outcome"] or ""]
        if data["duration_ms"] is not None:
            parts.append(f"{data['duration_ms']}ms")
        if data["error_code"]:
            parts.append(data["error_code"])
        parts.append(data["message"])
        return " ".join(part for part in parts if part)


class PerRequestFileHandler(logging.Handler):
    """Append each record that has a request_id to logs/requests/<request_id>.jsonl."""

    def __init__(self, directory: Path, formatter: JsonFormatter) -> None:
        super().__init__()
        self.directory = directory
        self.setFormatter(formatter)

    def emit(self, record: logging.LogRecord) -> None:
        request_id = (getattr(record, "rb_ctx", None) or context.current()).get("request_id")
        if not request_id:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            safe_name = "".join(ch for ch in request_id if ch.isalnum() or ch in "-_")
            with (self.directory / f"{safe_name}.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(self.format(record) + "\n")
        except Exception:  # never let logging break the workflow
            self.handleError(record)


class _ContextFilter(logging.Filter):
    """Capture the context at emit time so every handler sees the same values."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "rb_ctx"):
            record.rb_ctx = context.current()
        return True


def setup_logging(config: Any = None, *, force: bool = False) -> None:
    """Configure ReportBox logging from config. Safe to call many times."""
    if _state["configured"] and not force:
        return
    if config is None:
        from ..config import get_config

        config = get_config()
    from ..config import apply_tracing_env

    settings = config.settings
    log_cfg = settings.logging
    logs_dir = config.path(settings.paths.logs_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(ROOT_LOGGER)
    for handler in _state["handlers"]:
        logger.removeHandler(handler)
        handler.close()
    _state["handlers"] = []

    json_formatter = JsonFormatter(settings.environment, config.app.app_id)
    handlers: list[logging.Handler] = []

    main_file = RotatingFileHandler(
        logs_dir / "reportbox.jsonl",
        maxBytes=log_cfg.rotate_mb * 1024 * 1024,
        backupCount=log_cfg.backups,
        encoding="utf-8",
    )
    main_file.setFormatter(json_formatter)
    handlers.append(main_file)

    if log_cfg.per_request_files:
        handlers.append(PerRequestFileHandler(logs_dir / "requests", json_formatter))

    if log_cfg.console:
        console = logging.StreamHandler()
        console.setFormatter(ConsoleFormatter(settings.environment, config.app.app_id))
        handlers.append(console)

    context_filter = _ContextFilter()
    for handler in handlers:
        handler.addFilter(context_filter)
        logger.addHandler(handler)
    logger.setLevel(log_cfg.level)
    logger.propagate = False
    for name, level in log_cfg.modules.items():
        logging.getLogger(name).setLevel(level)

    apply_tracing_env(config)
    _state["handlers"] = handlers
    _state["configured"] = True
    _state["log_prompts"] = bool(log_cfg.log_prompts and settings.environment == "dev")
    log_event(
        Event.CONFIG_LOADED,
        f"ReportBox logging ready for app '{config.app.app_id}'",
        environment=settings.environment,
        database_profile=config.app.database_profile,
        llm_enabled=config.llm.enabled,
        prompt_set=config.app.prompt_set,
    )


def reset_logging() -> None:
    logger = logging.getLogger(ROOT_LOGGER)
    for handler in _state["handlers"]:
        logger.removeHandler(handler)
        handler.close()
    _state.update({"configured": False, "handlers": [], "log_prompts": False})


def prompt_logging_enabled() -> bool:
    return bool(_state.get("log_prompts"))


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{ROOT_LOGGER}.{name}" if name else ROOT_LOGGER)


def log_event(
    event: Event | str,
    message: str = "",
    *,
    outcome: str = "ok",
    level: int | None = None,
    logger: logging.Logger | None = None,
    duration_ms: float | None = None,
    error_code: str | None = None,
    exc_info: bool = False,
    **fields: Any,
) -> None:
    """Log one catalogue event. Unknown event names raise ``ValueError``."""
    name = Event(event).value
    if outcome not in _OUTCOME_LEVEL:
        raise ValueError(f"outcome must be one of {sorted(_OUTCOME_LEVEL)}")
    (logger or get_logger("events")).log(
        level if level is not None else _OUTCOME_LEVEL[outcome],
        message or name,
        exc_info=exc_info,
        extra={
            "event": name,
            "outcome": outcome,
            "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
            "error_code": error_code,
            "fields": fields,
        },
    )


def _is_pause(error: BaseException) -> bool:
    """LangGraph interrupts bubble up as GraphBubbleUp subclasses (matched by name: no langgraph import here)."""
    return any(cls.__name__ == "GraphBubbleUp" for cls in type(error).__mro__)


def step(name: str, agent: str | None = None) -> Callable[[F], F]:
    """Decorator: log step.started / step.completed / step.failed with duration."""

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with context.step_context(name, agent):
                started = time.perf_counter()
                log_event(Event.STEP_STARTED, f"{name} started")
                try:
                    result = func(*args, **kwargs)
                except ReportBoxError as error:
                    log_event(
                        Event.STEP_FAILED, error.message, outcome="fail",
                        duration_ms=(time.perf_counter() - started) * 1000,
                        error_code=error.code, **error.context,
                    )
                    raise
                except Exception as error:
                    if _is_pause(error):  # workflow waiting for human input, not a failure
                        log_event(Event.STEP_COMPLETED, f"{name} paused, waiting for input",
                                  duration_ms=(time.perf_counter() - started) * 1000, paused=True)
                        raise
                    log_event(
                        Event.STEP_FAILED, f"{type(error).__name__}: {error}", outcome="fail",
                        duration_ms=(time.perf_counter() - started) * 1000,
                        error_code=SYS_UNEXPECTED, exc_info=True,
                    )
                    raise
                log_event(
                    Event.STEP_COMPLETED, f"{name} completed",
                    duration_ms=(time.perf_counter() - started) * 1000,
                )
                return result

        return wrapper  # type: ignore[return-value]

    return decorator
