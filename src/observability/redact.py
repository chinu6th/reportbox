"""Remove secret values before anything is written to a log or audit file."""
from __future__ import annotations

from typing import Any

SENSITIVE_KEY_PARTS = ("password", "api_key", "apikey", "secret", "authorization", "credential")
MASK = "***"


def is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: (MASK if is_sensitive(str(key)) else redact(item)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value
