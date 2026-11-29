"""Prototype MCP client. Replaced in Phase 2 by src/db/mcp_client.py (official MCP SDK).

Phase 1: settings come from config/settings.yaml (mcp.url / mcp.command), and the
server command is started without a shell.
"""
import json
import shlex
import subprocess
from typing import Any

import httpx

from .config import get_config


class MCPClient:
    def __init__(self) -> None:
        self._process = None
        self._request_id = 0

    @staticmethod
    def _settings():
        return get_config().settings.mcp

    def available(self) -> bool:
        settings = self._settings()
        return bool(settings.url or settings.command)

    def _send_http(self, url: str, method: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = httpx.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": method, "arguments": arguments}},
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        if "error" in payload:
            raise RuntimeError(payload["error"])
        return payload.get("result", {})

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        settings = self._settings()
        if settings.url:
            return self._send_http(settings.url, name, arguments)
        if not settings.command:
            raise RuntimeError("No MCP server configured (settings.yaml: mcp.url or mcp.command)")

        if self._process is None:
            self._process = subprocess.Popen(
                shlex.split(settings.command, posix=False),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        self._request_id += 1
        request = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        if self._process.stdin is None or self._process.stdout is None:
            raise RuntimeError("Could not start the MCP server")
        self._process.stdin.write(json.dumps(request) + "\n")
        self._process.stdin.flush()
        response = json.loads(self._process.stdout.readline())
        if "error" in response:
            raise RuntimeError(response["error"])
        return response.get("result", {})

    def close(self) -> None:
        if self._process:
            self._process.terminate()
            self._process = None


mcp = MCPClient()
