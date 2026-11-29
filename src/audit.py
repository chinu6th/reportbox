"""Append-only audit trail (governance record, separate from diagnostic logs).

One JSON object per line in ``<audit_dir>/audit.jsonl``. Records are only ever
appended, never rewritten. Result rows and secrets must not be passed in.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .observability import context
from .observability.events import Event
from .observability.redact import redact


def audit_event(event: Event | str, *, actor: str = "system", outcome: str = "ok", config: Any = None, **fields: Any) -> dict[str, Any]:
    if config is None:
        from .config import get_config

        config = get_config()
    ctx = context.current()
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "env": config.settings.environment,
        "app_id": ctx["app_id"] or config.app.app_id,
        "request_id": ctx["request_id"],
        "event": Event(event).value,
        "actor": actor,
        "outcome": outcome,
    }
    for key, value in redact(fields).items():
        record.setdefault(key, value)

    path = config.path(config.settings.paths.audit_dir) / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
    return record
