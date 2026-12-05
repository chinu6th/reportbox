"""ReportBox MCP database server (stdio).

Wraps ReadQueryService for the configured application's database adapter.
Tools return ``{"ok": true, ...}`` or ``{"ok": false, "error_code", "message"}``.

Run:  python -m src.mcp_server.server
The active application comes from config (RB__SETTINGS__ACTIVE_APP to override).
"""
from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from ..db.service import ReadQueryService, json_value
from ..observability import ReportBoxError, get_logger, setup_logging
from ..observability.errors import SYS_UNEXPECTED

server = FastMCP("reportbox-db", log_level="WARNING")  # our own JSON logs carry the details
_service: ReadQueryService | None = None
_log = get_logger("mcp_server")


def service() -> ReadQueryService:
    global _service
    if _service is None:
        _service = ReadQueryService.from_config()
    return _service


def _error(error: Exception) -> dict[str, Any]:
    if isinstance(error, ReportBoxError):
        context = {key: json_value(value) if not isinstance(value, (list, dict)) else value
                   for key, value in error.context.items()}
        return {"ok": False, "error_code": error.code, "message": error.message, "context": context}
    _log.exception("unexpected MCP tool error", extra={"error_code": SYS_UNEXPECTED})
    return {"ok": False, "error_code": SYS_UNEXPECTED, "message": f"{type(error).__name__}: {error}"}


@server.tool()
def get_database_capabilities() -> dict[str, Any]:
    """Adapter, dialect, server version, allowlisted schemas, limits and policy version."""
    try:
        return {"ok": True, "capabilities": service().capabilities()}
    except Exception as error:
        return _error(error)


@server.tool()
def list_schema_objects() -> dict[str, Any]:
    """Tables, columns, primary keys and foreign keys visible in the allowlisted schemas."""
    try:
        return {"ok": True, "catalog": service().catalog().model_dump(mode="json")}
    except Exception as error:
        return _error(error)


@server.tool()
def explain_query(sql: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate the SQL and return its plan without executing it."""
    try:
        return {"ok": True, **service().explain(sql, params)}
    except Exception as error:
        return _error(error)


@server.tool()
def execute_read_query(
    request_id: str,
    sql: str,
    sql_hash: str,
    approval_ref: str,
    params: dict[str, Any] | None = None,
    max_rows: int | None = None,
) -> dict[str, Any]:
    """Execute exactly the approved SQL (hash-checked, revalidated, read-only, row-capped)."""
    try:
        result = service().execute(
            request_id=request_id, sql=sql, sql_hash=sql_hash,
            approval_ref=approval_ref, params=params, max_rows=max_rows,
        )
        return {"ok": True, "result": result.model_dump(mode="json")}
    except Exception as error:
        return _error(error)


def main() -> None:
    setup_logging()
    server.run()


if __name__ == "__main__":
    main()
