"""
Minimal, dependency-free MCP (Model Context Protocol) server core.

Implements the Streamable HTTP transport in its stateless form: every client
message arrives as an HTTP POST and every request gets a single JSON response
(no SSE stream, no Mcp-Session-Id). That is spec-compliant and keeps the
server horizontally scalable behind gunicorn — no sticky sessions needed.

Supported methods: initialize, ping, tools/list, tools/call, plus empty
resources/list and prompts/list for clients that probe them. Notifications
are accepted and ignored.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Optional

from agent_api.tools import ToolError

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

SERVER_INFO = {
    "name": "metalyzi",
    "title": "Metalyzi — UK property deal analyser",
    "version": "1.0.0",
}

SERVER_INSTRUCTIONS = (
    "Metalyzi analyses UK residential property investment deals. Typical flow: "
    "extract_listing (if you have a Rightmove/Zoopla/OnTheMarket URL) -> calculate_deal for "
    "the numbers -> analyse_deal for market data and an AI verdict -> check_licensing for HMO "
    "or Article 4 constraints -> save_deal to give the user a link to open it in Metalyzi. "
    "All money values are GBP; rents are per calendar month; rates are percentages unless a "
    "field says otherwise. Outputs are estimates, not financial, legal or tax advice."
)

# JSON-RPC error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


def negotiate_version(requested: Any) -> str:
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return LATEST_PROTOCOL_VERSION


def _error(msg_id: Any, code: int, message: str, data: Any = None) -> dict:
    err: dict = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def _result(msg_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def tool_result(payload: Any, protocol_version: str) -> dict:
    text = json.dumps(payload, default=str, ensure_ascii=False)
    result: dict = {"content": [{"type": "text", "text": text}], "isError": False}
    if protocol_version >= "2025-06-18" and isinstance(payload, dict):
        result["structuredContent"] = payload
    return result


def tool_error_result(code: str, message: str) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps({"error": code, "message": message})}],
        "isError": True,
    }


class McpServer:
    def __init__(
        self,
        list_tools: Callable[[], list[dict]],
        call_tool: Callable[[str, dict], Any],
        has_tool: Callable[[str], bool],
        logger=None,
    ):
        self.list_tools = list_tools
        self.call_tool = call_tool
        self.has_tool = has_tool
        self.logger = logger

    def handle_payload(self, raw_body: bytes, protocol_version: Optional[str]) -> Optional[Any]:
        """Process one HTTP body. Returns the JSON-able response, or None for 202."""
        try:
            message = json.loads(raw_body or b"")
        except (ValueError, UnicodeDecodeError):
            return _error(None, PARSE_ERROR, "Parse error: body must be JSON")

        version = negotiate_version(protocol_version)
        if isinstance(message, list):
            # JSON-RPC batch (allowed by 2025-03-26; harmless to support).
            if not message:
                return _error(None, INVALID_REQUEST, "Empty batch")
            responses = [r for r in (self.handle_message(m, version) for m in message) if r is not None]
            return responses or None
        return self.handle_message(message, version)

    def handle_message(self, message: Any, version: str) -> Optional[dict]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "Invalid JSON-RPC 2.0 message")

        msg_id = message.get("id")
        method = message.get("method")

        # Responses from the client (to server-initiated requests we never send).
        if method is None:
            return None
        # Notifications carry no id and get no response.
        if "id" not in message:
            return None
        if not isinstance(method, str):
            return _error(msg_id, INVALID_REQUEST, "method must be a string")

        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(msg_id, INVALID_PARAMS, "params must be an object")

        if method == "initialize":
            return _result(msg_id, {
                "protocolVersion": negotiate_version(params.get("protocolVersion")),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": SERVER_INSTRUCTIONS,
            })
        if method == "ping":
            return _result(msg_id, {})
        if method == "tools/list":
            return _result(msg_id, {"tools": self.list_tools()})
        if method == "resources/list":
            return _result(msg_id, {"resources": []})
        if method == "resources/templates/list":
            return _result(msg_id, {"resourceTemplates": []})
        if method == "prompts/list":
            return _result(msg_id, {"prompts": []})
        if method == "tools/call":
            return self._tools_call(msg_id, params, version)
        return _error(msg_id, METHOD_NOT_FOUND, f"Method not found: {method}")

    def _tools_call(self, msg_id: Any, params: dict, version: str) -> dict:
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not self.has_tool(name):
            return _error(msg_id, INVALID_PARAMS, f"Unknown tool: {name}")
        if not isinstance(arguments, dict):
            return _error(msg_id, INVALID_PARAMS, "arguments must be an object")
        try:
            payload = self.call_tool(name, arguments)
        except ToolError as exc:
            return _result(msg_id, tool_error_result(exc.code, exc.message))
        except Exception:
            if self.logger:
                self.logger.exception("[mcp] tool %s crashed", name)
            return _result(msg_id, tool_error_result("internal_error", "The tool failed unexpectedly. Retry or try another tool."))
        return _result(msg_id, tool_result(payload, version))
