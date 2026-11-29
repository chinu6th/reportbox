import json
import subprocess
from typing import Any

import httpx

from .config import MCP_POSTGRES_COMMAND, MCP_POSTGRES_URL


class MCPClient:
    def __init__(self) -> None:
        self._process = None
        self._request_id = 0

    def available(self) -> bool:
        return bool(MCP_POSTGRES_URL or MCP_POSTGRES_COMMAND)

    def _send_http(self, method: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = httpx.post(
            MCP_POSTGRES_URL,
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
        if MCP_POSTGRES_URL:
            return self._send_http(name, arguments)
        if not MCP_POSTGRES_COMMAND:
            raise RuntimeError("No PostgreSQL MCP server configured")

        if self._process is None:
            self._process = subprocess.Popen(
                MCP_POSTGRES_COMMAND,
                shell=True,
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
            raise RuntimeError("Could not start PostgreSQL MCP server")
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
