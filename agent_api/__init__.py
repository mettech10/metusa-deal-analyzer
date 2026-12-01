"""
Metalyzi Agent API — lets AI agents use Metalyzi's analysis engine.

Two front doors onto one tool registry (``agent_api.tools``):

* MCP (Model Context Protocol) server at ``POST /mcp`` — Streamable HTTP
  transport, stateless, JSON responses. Point Claude Desktop / Claude Code /
  Cursor / any MCP client at ``https://<backend>/mcp`` with an API key.
* REST at ``/v1/agent/*`` with an OpenAPI 3.1 spec at
  ``/v1/agent/openapi.json`` — for ChatGPT Actions, LangChain, n8n, Zapier or
  plain HTTP.

See docs/agent-api.md.
"""
from agent_api.routes import register_agent_api

__all__ = ["register_agent_api"]
