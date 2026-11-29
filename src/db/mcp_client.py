"""Client for the ReportBox MCP database server (official MCP Python SDK, stdio).

One server process and session are kept alive in a background thread with its
own event loop, so each call costs a round-trip, not a process start.
Error payloads from the server are raised as ReportBoxError with the same code.
"""
from __future__ import annotations

import asyncio
import atexit
import json
import sys
import threading
from datetime import timedelta
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ..config import ROOT, child_process_env, get_config
from ..contracts import QueryResult
from ..observability import ReportBoxError
from ..observability.errors import DB_MCP, all_codes
from .adapters import Catalog

_KNOWN_CODES = {code.code for code in all_codes()}


def _payload(result: Any) -> dict[str, Any]:
    data = getattr(result, "structuredContent", None)
    if isinstance(data, dict) and set(data) == {"result"} and isinstance(data["result"], dict):
        data = data["result"]
    if not isinstance(data, dict):
        text = "".join(getattr(block, "text", "") for block in getattr(result, "content", []) or [])
        try:
            data = json.loads(text) if text else {}
        except json.JSONDecodeError:
            data = {"ok": False, "error_code": DB_MCP, "message": text[:500]}
    if getattr(result, "isError", False) and data.get("ok") is not False:
        data = {"ok": False, "error_code": DB_MCP, "message": str(data)[:500]}
    return data


class McpDatabaseClient:
    def __init__(self, command: list[str], *, cwd: str, env: dict[str, str], call_timeout_s: float) -> None:
        self.command = command
        self.cwd = cwd
        self.env = env
        self.call_timeout_s = call_timeout_s
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session: ClientSession | None = None
        self._stop: asyncio.Event | None = None
        self._startup_error: BaseException | None = None
        self._catalog: Catalog | None = None
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- lifecycle
    async def _main(self, ready: threading.Event) -> None:
        params = StdioServerParameters(command=self.command[0], args=self.command[1:], cwd=self.cwd, env=self.env)
        self._stop = asyncio.Event()
        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._session = session
                    ready.set()
                    await self._stop.wait()
        except BaseException as error:  # noqa: BLE001 - reported to the caller
            self._startup_error = error
        finally:
            self._session = None
            ready.set()

    def _ensure_started(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            ready = threading.Event()
            self._startup_error = None
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._loop.run_until_complete, args=(self._main(ready),),
                name="reportbox-mcp-client", daemon=True,
            )
            self._thread.start()
            if not ready.wait(timeout=60) or self._session is None:
                raise ReportBoxError(
                    DB_MCP, f"MCP database server did not start: {self._startup_error or 'timeout'}",
                    command=" ".join(self.command),
                )

    def close(self) -> None:
        with self._lock:
            if self._loop is not None and self._stop is not None and self._session is not None:
                self._loop.call_soon_threadsafe(self._stop.set)
            if self._thread is not None:
                self._thread.join(timeout=10)
            self._loop = self._thread = self._session = self._stop = None

    # ----------------------------------------------------------------- calls
    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self._ensure_started()
        assert self._loop is not None and self._session is not None
        future = asyncio.run_coroutine_threadsafe(
            self._session.call_tool(tool, arguments or {}, read_timeout_seconds=timedelta(seconds=self.call_timeout_s)),
            self._loop,
        )
        try:
            result = future.result(timeout=self.call_timeout_s + 5)
        except Exception as error:
            raise ReportBoxError(DB_MCP, f"MCP call {tool} failed: {type(error).__name__}: {error}", tool=tool) from None
        payload = _payload(result)
        if not payload.get("ok"):
            code = payload.get("error_code")
            raise ReportBoxError(
                code if code in _KNOWN_CODES else DB_MCP,
                str(payload.get("message", "MCP tool failed")),
                tool=tool, **(payload.get("context") or {}),
            )
        return payload

    def capabilities(self) -> dict[str, Any]:
        return self.call("get_database_capabilities")["capabilities"]

    def catalog(self) -> Catalog:
        if self._catalog is None:
            self._catalog = Catalog.model_validate(self.call("list_schema_objects")["catalog"])
        return self._catalog

    def explain(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = self.call("explain_query", {"sql": sql, "params": params})
        return {"validation": payload["validation"], "plan": payload["plan"]}

    def execute(self, *, request_id: str, sql: str, sql_hash: str, approval_ref: str,
                params: dict[str, Any] | None = None, max_rows: int | None = None) -> QueryResult:
        payload = self.call("execute_read_query", {
            "request_id": request_id, "sql": sql, "sql_hash": sql_hash,
            "approval_ref": approval_ref, "params": params, "max_rows": max_rows,
        })
        return QueryResult.model_validate(payload["result"])


_client: McpDatabaseClient | None = None


def get_mcp_client() -> McpDatabaseClient:
    """Process-wide client for the active application's MCP database server."""
    global _client
    if _client is None:
        settings = get_config().settings.mcp
        command = settings.command or [sys.executable, "-m", "src.mcp_server.server"]
        _client = McpDatabaseClient(command, cwd=str(ROOT), env=child_process_env(),
                                    call_timeout_s=settings.call_timeout_s)
        atexit.register(_client.close)
    return _client


def reset_mcp_client() -> None:
    global _client
    if _client is not None:
        _client.close()
    _client = None
