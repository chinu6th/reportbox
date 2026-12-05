"""What the workflow uses to talk to the database.

- the catalog and execution go through the MCP server (the only execution path in DEV/UAT);
- validation also runs locally, before the human approval, using the same validator
  and the catalog served by MCP, so the user sees exactly what the server will check.
"""
from __future__ import annotations

from typing import Any, Protocol

from ..config import get_config
from ..config.schemas import DatabaseProfile
from ..contracts import QueryResult
from ..observability import current, new_request_id
from ..safety import Policy, ValidatedSQL, load_policy, validate_sql
from .adapters import Catalog, dialect_for


class DatabaseClient(Protocol):
    def capabilities(self) -> dict[str, Any]: ...
    def catalog(self) -> Catalog: ...
    def explain(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def execute(self, *, request_id: str, sql: str, sql_hash: str, approval_ref: str,
                params: dict[str, Any] | None = None, max_rows: int | None = None) -> QueryResult: ...


class DatabaseGateway:
    def __init__(self, client: DatabaseClient, profile: DatabaseProfile, policy: Policy) -> None:
        self.client = client
        self.profile = profile
        self.policy = policy

    @property
    def adapter_name(self) -> str:
        return self.profile.adapter

    @property
    def dialect(self) -> str:
        return dialect_for(self.profile.adapter)

    def catalog(self) -> Catalog:
        return self.client.catalog()

    def capabilities(self) -> dict[str, Any]:
        return self.client.capabilities()

    def schema_text(self) -> str:
        return self.catalog().describe()

    def validate(self, sql: str) -> ValidatedSQL:
        return validate_sql(sql, self.catalog(), dialect=self.dialect,
                            max_rows=self.profile.max_rows, policy=self.policy)

    def explain(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.client.explain(sql, params)

    def execute(self, *, sql: str, sql_hash: str, approval_ref: str,
                params: dict[str, Any] | None = None, max_rows: int | None = None) -> QueryResult:
        return self.client.execute(
            request_id=current()["request_id"] or new_request_id(), sql=sql, sql_hash=sql_hash,
            approval_ref=approval_ref, params=params, max_rows=max_rows,
        )


_gateway: DatabaseGateway | None = None


def get_gateway() -> DatabaseGateway:
    global _gateway
    if _gateway is None:
        from .mcp_client import get_mcp_client

        config = get_config()
        _gateway = DatabaseGateway(get_mcp_client(), config.database(), load_policy(config))
    return _gateway


def set_gateway(gateway: DatabaseGateway | None) -> None:
    """Replace the process gateway (tests, or a different client)."""
    global _gateway
    _gateway = gateway
