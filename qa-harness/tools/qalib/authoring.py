"""Client for the authoring MCP server (App/mcp), spoken over stdio JSON-RPC.

Two launch modes:

- ``AuthoringMCP(session_token=...)`` starts ``tools/authoring_bridge.ts``: the shipped
  server code with the connector sending a human session. This is how the harness
  builds fixtures (schemas, STEPs, transitions, sequences) through the same tools an
  agent would use.
- ``AuthoringMCP(agent_key=..., stock=True)`` starts ``App/mcp/run-mcp.sh`` exactly as
  the docs tell a customer to, with ``PONA_FLOW_KEY`` set. Use it to test what ships.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
from typing import Any

from . import config
from .client import summarize_tool_result

MCP_DIR = config.REPO_ROOT / "App" / "mcp"
BRIDGE = config.TOOLS_DIR / "authoring_bridge.ts"
PROTOCOL_VERSION = "2025-06-18"


class ToolError(Exception):
    """An authoring tool answered with ``isError`` (a validation or API failure)."""

    def __init__(self, tool: str, message: str, payload: Any = None):
        self.tool = tool
        self.message = message
        self.payload = payload
        super().__init__(f"{tool}: {message[:800]}")


class AuthoringMCP:
    def __init__(
        self,
        session_token: str = "",
        agent_key: str = "",
        space_id: str = "",
        stock: bool = False,
        trace: list[str] | None = None,
        api_base: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.session_token = session_token
        self.agent_key = agent_key
        self.space_id = space_id
        self.stock = stock
        self.trace: list[str] = trace if trace is not None else []
        self.api_base = api_base or config.API_BASE
        self.timeout = timeout
        self.proc: subprocess.Popen[str] | None = None
        self.stderr_lines: list[str] = []
        self._messages: "queue.Queue[dict[str, Any] | None]" = queue.Queue()
        self._next_id = 0
        self.server_info: dict[str, Any] = {}
        self.instructions = ""

    # -- process ----------------------------------------------------------

    def start(self) -> "AuthoringMCP":
        node = os.environ.get("PONA_FLOW_NODE") or shutil.which("node")
        if not node:
            raise RuntimeError("node is not on PATH; the authoring MCP needs Node.js")
        env = {
            key: value
            for key, value in os.environ.items()
            # The authoring server has no use for model credentials; keep them out of it.
            if not key.startswith(("PONA_FLOW_CHAT_", "PONA_FLOW_EMBED_"))
        }
        env["PONA_FLOW_API_BASE"] = self.api_base
        if self.space_id:
            env["PONA_FLOW_SPACE_ID"] = self.space_id
        if self.stock:
            command = [str(MCP_DIR / "run-mcp.sh")]
            env["PONA_FLOW_KEY"] = self.agent_key
            env.pop("PONA_FLOW_DISABLE_AUTH", None)
        else:
            command = [node, str(MCP_DIR / "node_modules" / "tsx" / "dist" / "cli.mjs"), str(BRIDGE)]
            env["QA_AUTHORING_SESSION"] = self.session_token
            env["QA_AUTHORING_AGENT_KEY"] = self.agent_key
        self.proc = subprocess.Popen(
            command,
            cwd=str(MCP_DIR),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        reply = self.rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pona-flow-qa-harness", "version": "1"},
            },
        )
        result = reply.get("result") or {}
        self.server_info = result.get("serverInfo") or {}
        self.instructions = str(result.get("instructions") or "")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def __enter__(self) -> "AuthoringMCP":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
        self.proc = None

    def _pump_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self.stderr_lines.append(f"[non-protocol stdout] {line[:300]}")
                continue
            if isinstance(message, dict):
                self._messages.put(message)
        self._messages.put(None)

    def _pump_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            self.stderr_lines.append(line.rstrip())

    def _send(self, message: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeError("authoring MCP is not running")
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    # -- protocol ---------------------------------------------------------

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request and return the matching JSON-RPC reply."""
        self._next_id += 1
        rpc_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}})
        while True:
            try:
                message = self._messages.get(timeout=self.timeout)
            except queue.Empty:
                raise TimeoutError(f"authoring MCP did not answer {method} within {self.timeout}s")
            if message is None:
                tail = "\n".join(self.stderr_lines[-15:])
                raise RuntimeError(f"authoring MCP exited before answering {method}:\n{tail}")
            if message.get("id") == rpc_id:
                return message

    def list_tools(self) -> list[dict[str, Any]]:
        return list((self.rpc("tools/list").get("result") or {}).get("tools") or [])

    def call_raw(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call a tool without raising: ``{"is_error", "payload", "message", "rpc_error"}``."""
        args = dict(arguments or {})
        reply = self.rpc("tools/call", {"name": tool, "arguments": args})
        summary = summarize_tool_result(reply)
        outcome = "ERROR" if summary["is_error"] else "ok"
        detail = f" {summary['message'][:240]}" if summary["is_error"] else ""
        self.trace.append(
            f"[authoring-mcp] {tool}({json.dumps(args, default=str)[:400]}) -> {outcome}{detail}"
        )
        return summary

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """Call a tool that is expected to succeed and return its JSON payload."""
        if self.space_id and "space_id" not in arguments:
            arguments["space_id"] = self.space_id
        summary = self.call_raw(tool, arguments)
        payload = summary["payload"]
        if summary["is_error"] or summary["rpc_error"]:
            message = summary["message"]
            if isinstance(payload, dict) and payload.get("error"):
                message = str(payload["error"])
            raise ToolError(tool, message, payload)
        return payload if isinstance(payload, dict) else {"value": payload}
