"""Model Context Protocol (MCP) JSON-RPC 2.0 stdio server for AI agent integration."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from emg_export import __version__
from emg_export.agent_tools import AgentToolkit, get_mcp_tool_schemas

MCP_PROTOCOL_VERSION = "2024-11-05"


class MCPServer:
    """Lightweight JSON-RPC 2.0 MCP server exposing biomedical EMG tools to AI agents."""

    def __init__(self, toolkit: AgentToolkit | None = None) -> None:
        self.toolkit = toolkit or AgentToolkit()

    def handle_request(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request and return the response (or None for notifications)."""
        req_id = message.get("id")
        method = message.get("method", "")
        params = message.get("params") or {}

        # Notifications have no `id` and expect no response
        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "emg-export-mcp", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": get_mcp_tool_schemas()},
            }

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                output = self.toolkit.dispatch(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(output, indent=2)}],
                        "structuredContent": output,
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Tool error: {exc}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> None:
        """Run line-delimited JSON-RPC 2.0 loop over stdin/stdout."""
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue

            response = self.handle_request(request)
            if response is not None:
                sys.stdout.write(json.dumps(response) + "\n")
                sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the emg_export MCP stdio server for AI agents."
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path.cwd(),
        help="Root directory accessible to agent tool calls.",
    )
    args = parser.parse_args()
    server = MCPServer(AgentToolkit(workspace_root=args.workspace))
    server.serve_stdio()


if __name__ == "__main__":
    main()
