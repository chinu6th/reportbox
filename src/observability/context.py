"""Correlation context (P5).

``request_id``, ``app_id``, ``step`` and ``agent`` are held in context variables,
so every log line written inside a request carries them without passing them
through function arguments.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Iterator
from uuid import uuid4

_request_id: ContextVar[str | None] = ContextVar("rb_request_id", default=None)
_app_id: ContextVar[str | None] = ContextVar("rb_app_id", default=None)
_step: ContextVar[str | None] = ContextVar("rb_step", default=None)
_agent: ContextVar[str | None] = ContextVar("rb_agent", default=None)


def new_request_id() -> str:
    """Readable, sortable, unique id, e.g. ``RB-20261129-153012-a1b2c3``."""
    return f"RB-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"


@contextmanager
def request_context(request_id: str | None = None, app_id: str | None = None) -> Iterator[str]:
    rid = request_id or new_request_id()
    tokens = [(_request_id, _request_id.set(rid))]
    if app_id is not None:
        tokens.append((_app_id, _app_id.set(app_id)))
    try:
        yield rid
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


@contextmanager
def step_context(step: str, agent: str | None = None) -> Iterator[None]:
    tokens = [(_step, _step.set(step))]
    if agent is not None:
        tokens.append((_agent, _agent.set(agent)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def current() -> dict[str, str | None]:
    return {
        "request_id": _request_id.get(),
        "app_id": _app_id.get(),
        "step": _step.get(),
        "agent": _agent.get(),
    }
