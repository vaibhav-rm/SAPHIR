"""Model Context Protocol server: expose SAPHIR as an MCP tool server.

MCP is how desktop AI clients (Claude Desktop, Cursor, Zed, custom hosts) add
new capabilities. Running ``saphir mcp`` turns the six harness tools into MCP
tools, so an assistant can pair, send tasks, serve, inspect the audit sidecar
and close a SAPHIR link without any SAPHIR-specific glue code.

Transport is JSON-RPC 2.0 over stdin/stdout, one message per line — the stdio
MCP profile. Nothing else may be written to stdout, so all diagnostics go to
stderr.

Supported methods: ``initialize``, ``notifications/initialized``, ``ping``,
``tools/list``, ``tools/call``. Unsupported requests get a JSON-RPC error
rather than silence, so a client can tell "not implemented" from "hung".
"""
from __future__ import annotations

import json
import sys
from typing import Callable, TextIO

from .. import __version__
from .tools import ToolBridge

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "saphir"


def _mcp_tools(bridge: ToolBridge) -> list[dict]:
    """Convert OpenAI-style function specs into MCP tool descriptors."""
    tools = []
    for spec in bridge.specs():
        fn = spec["function"]
        tools.append({
            "name": fn["name"],
            "description": fn.get("description", ""),
            "inputSchema": fn.get("parameters", {"type": "object", "properties": {}}),
        })
    return tools


class McpServer:
    """Line-delimited JSON-RPC 2.0 server over a pair of text streams."""

    def __init__(self, bridge: ToolBridge, stdin: TextIO | None = None,
                 stdout: TextIO | None = None, log: Callable[[str], None] | None = None):
        self.bridge = bridge
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.log = log or (lambda msg: print(msg, file=sys.stderr, flush=True))
        self._tools = _mcp_tools(bridge)

    # ---- framing ----
    def _write(self, msg: dict) -> None:
        self.stdout.write(json.dumps(msg) + "\n")
        self.stdout.flush()

    def _error(self, msg_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id,
                "error": {"code": code, "message": message}}

    # ---- handlers ----
    def handle(self, request: dict) -> dict | None:
        """Return the response object, or None for notifications."""
        method = request.get("method")
        msg_id = request.get("id")
        is_notification = "id" not in request
        params = request.get("params") or {}

        if method == "initialize":
            return self._result(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__,
                               "title": "SAPHIR"},
                "instructions": (
                    "SAPHIR gives you an authenticated, encrypted, auditable link "
                    "to a peer AI. Start with saphir_status, then saphir_pair or "
                    "saphir_send_task. Slots must stay small: the whole frame is "
                    "capped at 200 bytes."
                ),
            })

        if method in ("notifications/initialized", "notifications/cancelled"):
            return None

        if method == "ping":
            return self._result(msg_id, {})

        if method == "tools/list":
            return self._result(msg_id, {"tools": self._tools})

        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                return self._result(msg_id, self._tool_error("missing tool name"))
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return self._result(msg_id, self._tool_error("arguments must be an object"))
            return self._result(msg_id, self._call_tool(name, arguments))

        if is_notification:
            self.log(f"[mcp] ignored notification {method!r}")
            return None
        return self._error(msg_id, -32601, f"method not found: {method!r}")

    def _call_tool(self, name: str, arguments: dict) -> dict:
        result = self.bridge.call(name, arguments)
        text = json.dumps(result, default=str)
        out = {"content": [{"type": "text", "text": text}],
               "isError": not result.get("ok", False)}
        if isinstance(result, dict) and result.get("state"):
            out["structuredContent"] = result
        return out

    @staticmethod
    def _tool_error(message: str) -> dict:
        return {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": message})}],
                "isError": True}

    def _result(self, msg_id, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    # ---- loop ----
    def serve_forever(self) -> int:
        self.log(f"[mcp] {SERVER_NAME} {__version__} on stdio "
                 f"(transport={self.bridge.harness.transport.name}, "
                 f"agent={self.bridge.harness.cfg.agent_id})")
        for line in self.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as e:
                self._write(self._error(None, -32700, f"parse error: {e}"))
                continue
            if not isinstance(request, dict):
                self._write(self._error(None, -32600,
                                        "invalid request: expected a JSON object"))
                continue
            try:
                response = self.handle(request)
            except Exception as e:  # a tool bug must not kill the server
                self.log(f"[mcp] internal error: {type(e).__name__}: {e}")
                if "id" in request:
                    self._write(self._error(request.get("id"), -32603,
                                            f"internal error: {e}"))
                continue
            if response is not None:
                self._write(response)
        self.log("[mcp] stdin closed, exiting")
        return 0


def claude_desktop_config(args: list[str] | None = None) -> str:
    """A ready-to-paste mcpServers block for an MCP client."""
    args = args or ["mcp", "--demo"]
    return json.dumps({"mcpServers": {"saphir": {"command": "saphir", "args": args}}},
                      indent=2)
