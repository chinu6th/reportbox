"""Adapter registry (P2).

Adapters are imported lazily, so a database driver is loaded only when its
adapter is used. Adding a database = one adapter module + one registry entry +
its integration tests + a row in docs/adapter_matrix.md.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass

from ...config.schemas import DatabaseProfile
from ...observability.errors import CFG_ADAPTER_UNAVAILABLE, ReportBoxError
from .base import AdapterResult, Capabilities, Catalog, DatabaseAdapter, PlanInfo


@dataclass(frozen=True)
class AdapterSpec:
    module: str
    class_name: str
    sqlglot_dialect: str


_ADAPTERS: dict[str, AdapterSpec] = {
    "postgresql": AdapterSpec("src.db.adapters.postgresql", "PostgresAdapter", "postgres"),
}
_CUSTOM: dict[str, type[DatabaseAdapter]] = {}


def register_adapter(name: str, adapter_class: type[DatabaseAdapter]) -> None:
    """Register an adapter class directly (used by tests and plug-ins)."""
    _CUSTOM[name] = adapter_class


def available_adapters() -> list[str]:
    return sorted(set(_ADAPTERS) | set(_CUSTOM))


def _unavailable(name: str) -> ReportBoxError:
    return ReportBoxError(
        CFG_ADAPTER_UNAVAILABLE,
        f"Database adapter '{name}' is not available; available: {available_adapters()}",
        adapter=name,
    )


def dialect_for(name: str) -> str:
    if name in _CUSTOM:
        return _CUSTOM[name].sqlglot_dialect
    if name in _ADAPTERS:
        return _ADAPTERS[name].sqlglot_dialect
    raise _unavailable(name)


def adapter_class(name: str) -> type[DatabaseAdapter]:
    if name in _CUSTOM:
        return _CUSTOM[name]
    spec = _ADAPTERS.get(name)
    if spec is None:
        raise _unavailable(name)
    return getattr(importlib.import_module(spec.module), spec.class_name)


def create_adapter(profile: DatabaseProfile) -> DatabaseAdapter:
    return adapter_class(profile.adapter)(profile)


__all__ = [
    "AdapterResult", "Capabilities", "Catalog", "DatabaseAdapter", "PlanInfo",
    "adapter_class", "available_adapters", "create_adapter", "dialect_for", "register_adapter",
]
