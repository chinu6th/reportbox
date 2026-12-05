"""Database adapter interface (P2).

Everything outside ``src/db/adapters`` talks to databases only through this
interface. An adapter owns the driver, connection handling, read-only
enforcement, timeouts, parameter binding and catalog introspection for one
database family.
"""
from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from ...config.schemas import DatabaseProfile
from ...contracts import ForeignKey, SchemaTable


class Capabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str
    dialect: str
    server_version: str | None = None
    read_only_method: str
    timeout_method: str
    supports_explain: bool
    supports_cancel: bool
    param_style: str = ":name"


class Catalog(BaseModel):
    """What the connected identity can see in the allowlisted schemas."""

    model_config = ConfigDict(extra="forbid")

    adapter: str
    database: str | None = None
    schemas: list[str]
    tables: list[SchemaTable] = Field(default_factory=list)
    foreign_keys: list[ForeignKey] = Field(default_factory=list)

    @property
    def catalog_hash(self) -> str:
        payload = json.dumps(
            {"tables": [t.model_dump() for t in self.tables], "fks": [f.model_dump() for f in self.foreign_keys]},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def table(self, schema: str, name: str) -> SchemaTable | None:
        schema, name = schema.lower(), name.lower()
        return next((t for t in self.tables if t.schema_name.lower() == schema and t.name.lower() == name), None)

    def find(self, name: str) -> list[SchemaTable]:
        return [t for t in self.tables if t.name.lower() == name.lower()]

    def sqlglot_mapping(self) -> dict[str, dict[str, dict[str, str]]]:
        mapping: dict[str, dict[str, dict[str, str]]] = {}
        for table in self.tables:
            mapping.setdefault(table.schema_name, {})[table.name] = {c.name: c.data_type for c in table.columns}
        return mapping

    def describe(self) -> str:
        """Compact text description for prompts and logs."""
        lines = []
        for table in self.tables:
            cols = ", ".join(
                f"{c.name} {c.data_type}{' PK' if c.name in table.primary_key else ''}" for c in table.columns
            )
            lines.append(f"{table.schema_name}.{table.name}({cols})")
        for fk in self.foreign_keys:
            lines.append(f"FK {fk.schema_name}.{fk.table}.{fk.column} -> {fk.ref_schema}.{fk.ref_table}.{fk.ref_column}")
        return "\n".join(lines)


class PlanInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_type: str | None = None
    total_cost: float | None = None
    plan_rows: float | None = None


@dataclass
class AdapterResult:
    columns: list[str]
    rows: list[dict[str, Any]]
    truncated: bool
    duration_ms: float


class DatabaseAdapter(ABC):
    name: ClassVar[str]
    sqlglot_dialect: ClassVar[str]

    def __init__(self, profile: DatabaseProfile) -> None:
        self.profile = profile

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def introspect(self) -> Catalog:
        """Tables, columns and keys of the profile's allowlisted schemas visible to this identity."""

    @abstractmethod
    def explain(self, sql: str, params: dict[str, Any] | None = None) -> PlanInfo:
        """Plan the query without executing it."""

    @abstractmethod
    def execute(self, sql: str, params: dict[str, Any] | None, *, max_rows: int, timeout_ms: int) -> AdapterResult:
        """Run one read-only query in a read-only transaction; return at most max_rows rows."""

    def cancel(self) -> None:  # optional
        return None

    def close(self) -> None:  # optional
        return None
