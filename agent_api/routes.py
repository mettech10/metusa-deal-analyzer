"""
HTTP surface for the agent API.

    POST /mcp                       MCP Streamable HTTP endpoint (alias /v1/agent/mcp)
    GET  /v1/agent                  discovery document (public)
    GET  /v1/agent/tools            tool catalogue with JSON Schemas (public)
    POST /v1/agent/tools/<name>     invoke a tool (API key or session)
    GET  /v1/agent/openapi.json     OpenAPI 3.1 spec (public) — ChatGPT Actions etc.
    GET  /v1/agent/keys             list my API keys          (session only)
    POST /v1/agent/keys             create a key, shown once  (session only)
    DELETE /v1/agent/keys/<id>      revoke a key              (session only)
"""
from __future__ import annotations

import hashlib
import os
import time

import requests
from flask import Response, jsonify, request
from limits import parse_many

from agent_api import keys as key_mod
from agent_api.auth import AuthError, Principal, authenticate, invalidate_key, raw_credential
from agent_api.mcp import SUPPORTED_PROTOCOL_VERSIONS, McpServer
from agent_api.tools import TOOLS, ToolContext, ToolError, get_tool

API_VERSION = "1.0.0"
DEFAULT_TOOL_LIMIT = "60 per minute;2000 per day"
ENDPOINT_LIMIT = "240 per minute"
_MAX_BODY_BYTES = 256 * 1024


def agent_api_enabled() -> bool:
    return (os.environ.get("AGENT_API_ENABLED", "true").strip().lower() not in ("0", "false", "off", "no"))


def _credential_rate_key() -> str:
    """Rate-limit bucket for the endpoint itself, before auth is resolved."""
    cred = raw_credential()
    if cred:
        return "agentcred:" + hashlib.sha256(cred.encode("utf-8")).hexdigest()[:24]
    return "agentip:" + (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
                         or request.remote_addr or "unknown")


def _public_base_url() -> str:
    configured = (os.environ.get("AGENT_API_PUBLIC_URL") or "").rstrip("/")
    if configured:
        return configured
    root = request.url_root.rstrip("/")
    if request.headers.get("X-Forwarded-Proto", "").lower() == "https" and root.startswith("http://"):
        root = "https://" + root[len("http://"):]
    return root


def _auth_error_response(exc: AuthError):
    resp = jsonify({"error": exc.code, "message": exc.message})
    resp.status_code = exc.status
    if exc.status == 401:
        resp.headers["WWW-Authenticate"] = 'Bearer realm="metalyzi", error="invalid_token"'
    return resp


def register_agent_api(app, limiter, deps: dict | None = None) -> None:
    deps = dict(deps or {})

    # ── Tool execution (shared by MCP + REST) ────────────────────────────

    def _enforce_tool_limit(tool, principal: Principal) -> None:
        items = parse_many(tool.rate_limit or DEFAULT_TOOL_LIMIT)
        strategy = limiter.limiter
        ident = ("agent-tool", tool.name, principal.rate_key)
        for item in items:
            if not strategy.test(item, *ident):
                raise ToolError(
                    f"Rate limit reached for {tool.name} ({item}). Try again later.",
                    "rate_limited",
                    429,
                )
        for item in items:
            strategy.hit(item, *ident)

    def _enforce_subscription(tool, principal: Principal) -> None:
        if not tool.premium:
            return
        if os.environ.get("REQUIRE_SUBSCRIPTION", "").lower() != "true":
            return
        check = deps.get("check_subscription")
        if check and not check((principal.email or "").lower()):
            raise ToolError(
                f"{tool.name} needs an active Metalyzi subscription. Upgrade at https://metalyzi.co.uk/#pricing",
                "subscription_required",
                402,
            )

    def execute_tool(name: str, arguments: dict, principal: Principal):
        tool = get_tool(name)
        if tool is None:
            raise ToolError(f"Unknown tool: {name}", "unknown_tool", 404)
        _enforce_subscription(tool, principal)
        _enforce_tool_limit(tool, principal)
        started = time.monotonic()
        outcome = "ok"
        try:
            return tool.handler(arguments, ToolContext(app=app, principal=principal, deps=deps))
        except ToolError as exc:
            outcome = exc.code
            raise
        except Exception:
            outcome = "crash"
            raise
        finally:
            app.logger.info(
                "[agent] tool=%s user=%s via=%s key=%s outcome=%s ms=%d",
                name, principal.user_id, principal.via, principal.key_id or "-",
                outcome, int((time.monotonic() - started) * 1000),
            )

    def tool_catalogue() -> list[dict]:
        return [
            {**t.mcp_definition(), "premium": t.premium, "readOnly": t.read_only}
            for t in TOOLS
        ]

    def _disabled():
        return jsonify({"error": "agent_api_disabled", "message": "The agent API is disabled on this server."}), 404

    # ── MCP ──────────────────────────────────────────────────────────────

    @limiter.limit(ENDPOINT_LIMIT, key_func=_credential_rate_key)
    def mcp_endpoint():
        if not agent_api_enabled():
            return _disabled()
        if request.method != "POST":
            # Stateless server: no server→client SSE stream, no sessions.
            resp = Response(status=405)
            resp.headers["Allow"] = "POST"
            return resp

        header_version = request.headers.get("MCP-Protocol-Version")
        if header_version and header_version not in SUPPORTED_PROTOCOL_VERSIONS:
            return jsonify({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32600, "message": f"Unsupported MCP-Protocol-Version: {header_version}",
                          "data": {"supported": list(SUPPORTED_PROTOCOL_VERSIONS)}},
            }), 400

        try:
            principal = authenticate()
        except AuthError as exc:
            return _auth_error_response(exc)

        if request.content_length and request.content_length > _MAX_BODY_BYTES:
            return jsonify({"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32600, "message": "Request too large"}}), 413

        server = McpServer(
            list_tools=lambda: [t.mcp_definition() for t in TOOLS],
            call_tool=lambda name, args: execute_tool(name, args, principal),
            has_tool=lambda name: get_tool(name) is not None,
            logger=app.logger,
        )
        result = server.handle_payload(request.get_data(cache=False), header_version)
        if result is None:
            return Response(status=202)
        return jsonify(result)

    for rule, endpoint in (("/mcp", "agent_mcp"), ("/v1/agent/mcp", "agent_mcp_v1")):
        app.add_url_rule(rule, endpoint, mcp_endpoint, methods=["GET", "POST", "DELETE"])

    # ── REST ─────────────────────────────────────────────────────────────

    @app.route("/v1/agent", methods=["GET"])
    @limiter.limit("60 per minute")
    def agent_discovery():
        if not agent_api_enabled():
            return _disabled()
        base = _public_base_url()
        return jsonify({
            "name": "Metalyzi Agent API",
            "version": API_VERSION,
            "description": "Let AI agents analyse UK property deals with Metalyzi.",
            "auth": {
                "type": "bearer",
                "header": "Authorization: Bearer mlz_live_...",
                "createKeyUrl": "https://metalyzi.co.uk/settings/api-keys",
            },
            "mcp": {"url": f"{base}/mcp", "transport": "streamable-http",
                    "protocolVersions": list(SUPPORTED_PROTOCOL_VERSIONS)},
            "rest": {"tools": f"{base}/v1/agent/tools", "invoke": f"{base}/v1/agent/tools/{{name}}",
                     "openapi": f"{base}/v1/agent/openapi.json"},
            "tools": [t.name for t in TOOLS],
            "docs": "https://github.com/mettech10/metusa-deal-analyzer/blob/master/docs/agent-api.md",
        })

    @app.route("/v1/agent/tools", methods=["GET"])
    @limiter.limit("60 per minute")
    def agent_tools_list():
        if not agent_api_enabled():
            return _disabled()
        return jsonify({"tools": tool_catalogue()})

    @app.route("/v1/agent/tools/<name>", methods=["POST"])
    @limiter.limit(ENDPOINT_LIMIT, key_func=_credential_rate_key)
    def agent_tool_invoke(name: str):
        if not agent_api_enabled():
            return _disabled()
        try:
            principal = authenticate()
        except AuthError as exc:
            return _auth_error_response(exc)
        if get_tool(name) is None:
            return jsonify({"ok": False, "error": {"code": "unknown_tool", "message": f"Unknown tool: {name}"}}), 404
        if request.content_length and request.content_length > _MAX_BODY_BYTES:
            return jsonify({"ok": False, "error": {"code": "payload_too_large", "message": "Request too large"}}), 413
        args = request.get_json(silent=True) if request.data else {}
        if not isinstance(args, dict):
            return jsonify({"ok": False, "error": {"code": "validation_error",
                                                   "message": "Body must be a JSON object of tool arguments"}}), 400
        try:
            result = execute_tool(name, args, principal)
        except ToolError as exc:
            return jsonify({"ok": False, "error": {"code": exc.code, "message": exc.message}}), exc.status
        except Exception:
            app.logger.exception("[agent] REST tool %s crashed", name)
            return jsonify({"ok": False, "error": {"code": "internal_error",
                                                   "message": "The tool failed unexpectedly"}}), 500
        return jsonify({"ok": True, "tool": name, "result": result})

    @app.route("/v1/agent/openapi.json", methods=["GET"])
    @limiter.limit("60 per minute")
    def agent_openapi():
        if not agent_api_enabled():
            return _disabled()
        return jsonify(build_openapi(_public_base_url()))

    # ── Key management (signed-in users only; keys can't mint keys) ──────

    def _session_principal():
        return authenticate(allow_api_key=False, allow_session=True)

    @app.route("/v1/agent/keys", methods=["GET"])
    @limiter.limit("30 per minute")
    def agent_keys_list():
        try:
            principal = _session_principal()
            rows = key_mod.get_store().list(principal.user_id)
        except AuthError as exc:
            return _auth_error_response(exc)
        except requests.RequestException as exc:
            app.logger.error("[agent] key list failed: %s", exc)
            return jsonify({"error": "storage_unavailable",
                            "message": "Could not load API keys. Apply the agent_api_keys migration and retry."}), 503
        return jsonify({"keys": [key_mod.public_view(r) for r in rows]})

    @app.route("/v1/agent/keys", methods=["POST"])
    @limiter.limit("10 per minute")
    def agent_keys_create():
        try:
            principal = _session_principal()
            body = request.get_json(silent=True) or {}
            name = key_mod.clean_name(body.get("name"))
            row, plaintext = key_mod.get_store().create(principal.user_id, principal.email, name)
        except AuthError as exc:
            return _auth_error_response(exc)
        except key_mod.KeyStoreError as exc:
            return jsonify({"error": exc.code, "message": exc.message}), exc.status
        except requests.RequestException as exc:
            app.logger.error("[agent] key create failed: %s", exc)
            return jsonify({"error": "storage_unavailable",
                            "message": "Could not create API key. Apply the agent_api_keys migration and retry."}), 503
        return jsonify({
            **key_mod.public_view(row),
            "key": plaintext,
            "warning": "Copy this key now — it will not be shown again.",
        }), 201

    @app.route("/v1/agent/keys/<key_id>", methods=["DELETE"])
    @limiter.limit("30 per minute")
    def agent_keys_revoke(key_id: str):
        try:
            principal = _session_principal()
            row = key_mod.get_store().revoke(principal.user_id, key_id)
        except AuthError as exc:
            return _auth_error_response(exc)
        except key_mod.KeyStoreError as exc:
            return jsonify({"error": exc.code, "message": exc.message}), exc.status
        except requests.RequestException as exc:
            app.logger.error("[agent] key revoke failed: %s", exc)
            return jsonify({"error": "storage_unavailable", "message": "Could not revoke API key"}), 503
        invalidate_key(key_id)
        return jsonify(key_mod.public_view(row))


def build_openapi(base_url: str) -> dict:
    paths: dict = {}
    for tool in TOOLS:
        paths[f"/v1/agent/tools/{tool.name}"] = {
            "post": {
                "operationId": tool.name,
                "summary": tool.title,
                "description": tool.description,
                "x-openai-isConsequential": not tool.read_only,
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": tool.input_schema}},
                },
                "responses": {
                    "200": {
                        "description": "Tool result",
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ToolSuccess"}}},
                    },
                    "default": {
                        "description": "Error",
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ToolFailure"}}},
                    },
                },
            }
        }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Metalyzi Agent API",
            "version": API_VERSION,
            "description": (
                "Analyse UK property investment deals: deal metrics, AI verdicts, listing extraction, "
                "stamp duty, licensing, comparables, crime and Ltd-company comparisons. Authenticate with "
                "a Metalyzi API key (Authorization: Bearer mlz_live_...). Outputs are estimates, not advice."
            ),
        },
        "servers": [{"url": base_url}],
        "security": [{"bearerAuth": []}],
        "paths": paths,
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer", "description": "Metalyzi API key (mlz_live_...)"},
            },
            "schemas": {
                "ToolSuccess": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean", "const": True},
                        "tool": {"type": "string"},
                        "result": {"type": "object", "additionalProperties": True},
                    },
                    "required": ["ok", "result"],
                },
                "ToolFailure": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean", "const": False},
                        "error": {
                            "type": "object",
                            "properties": {"code": {"type": "string"}, "message": {"type": "string"}},
                        },
                    },
                },
            },
        },
    }
