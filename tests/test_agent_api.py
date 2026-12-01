"""
Agent API — MCP server (/mcp), REST tools (/v1/agent/*), API keys.

Offline: Supabase is unset so the in-memory key/deal stores are used, and
session auth is stubbed. No network calls.
"""
import json
import os
import sys
from pathlib import Path

import pytest

os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.setdefault("FLASK_ENV", "testing")
for _var in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY", "NEXT_PUBLIC_SUPABASE_URL"):
    os.environ.pop(_var, None)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_api import auth as agent_auth  # noqa: E402
from agent_api import keys as agent_keys  # noqa: E402
from agent_api import tools as agent_tools  # noqa: E402
from agent_api.mcp import LATEST_PROTOCOL_VERSION  # noqa: E402

USER = {"id": "22222222-2222-2222-2222-222222222222", "email": "agent@metalyzi.co.uk"}
SESSION_TOKEN = "session-jwt-for-tests"


@pytest.fixture
def app_module(monkeypatch):
    for var in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY", "SUPABASE_SERVICE_ROLE_KEY", "NEXT_PUBLIC_SUPABASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("REQUIRE_SUBSCRIPTION", raising=False)
    import app as module
    import deals_api

    deals_api.reset_memory_store()
    agent_keys.reset_memory_store()
    agent_auth.clear_cache()
    monkeypatch.setattr(
        deals_api, "fetch_supabase_user",
        lambda token: dict(USER) if token == SESSION_TOKEN else None,
    )
    module.limiter.reset()
    module.app.config["TESTING"] = True
    return module


@pytest.fixture
def client(app_module):
    return app_module.app.test_client()


@pytest.fixture
def api_key():
    _, plaintext = agent_keys.memory_store().create(USER["id"], USER["email"], "pytest")
    return plaintext


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def rpc(client, token, method, params=None, msg_id=1, headers=None):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    resp = client.post(
        "/mcp", json=body,
        headers={**_auth(token), "Accept": "application/json, text/event-stream", **(headers or {})},
    )
    return resp


# ── Keys ──────────────────────────────────────────────────────────────────

def test_key_format_and_hash():
    key = agent_keys.generate_key()
    assert key.startswith("mlz_live_") and len(key) > 40
    assert agent_keys.looks_like_api_key(key)
    assert not agent_keys.looks_like_api_key("eyJhbGciOi.jwt.token")
    assert agent_keys.hash_key(key) == agent_keys.hash_key(key)
    assert agent_keys.hash_key(key) != key


def test_key_lifecycle_via_session(client):
    resp = client.post("/v1/agent/keys", json={"name": "Claude Desktop"}, headers=_auth(SESSION_TOKEN))
    assert resp.status_code == 201
    created = resp.get_json()
    assert created["key"].startswith("mlz_live_")
    assert created["prefix"] == created["key"][: len(created["prefix"])]
    assert "key_hash" not in created and "keyHash" not in created

    listed = client.get("/v1/agent/keys", headers=_auth(SESSION_TOKEN)).get_json()["keys"]
    assert [k["name"] for k in listed] == ["Claude Desktop"]
    assert all("key" not in k for k in listed)

    # The new key works…
    assert rpc(client, created["key"], "ping").status_code == 200
    # …until revoked (and the auth cache is invalidated immediately).
    resp = client.delete(f"/v1/agent/keys/{created['id']}", headers=_auth(SESSION_TOKEN))
    assert resp.status_code == 200 and resp.get_json()["revokedAt"]
    assert rpc(client, created["key"], "ping").status_code == 401


def test_api_key_cannot_manage_keys(client, api_key):
    assert client.get("/v1/agent/keys", headers=_auth(api_key)).status_code == 403
    assert client.post("/v1/agent/keys", json={}, headers=_auth(api_key)).status_code == 403


def test_key_management_requires_auth(client):
    assert client.get("/v1/agent/keys").status_code == 401
    assert client.post("/v1/agent/keys", json={}, headers=_auth("bad-token")).status_code == 401


def test_cannot_revoke_someone_elses_key(client):
    other_row, _ = agent_keys.memory_store().create("someone-else", None, "theirs")
    resp = client.delete(f"/v1/agent/keys/{other_row['id']}", headers=_auth(SESSION_TOKEN))
    assert resp.status_code == 404
    assert agent_keys.memory_store().rows[other_row["id"]]["revoked_at"] is None


def test_key_limit(client):
    for i in range(agent_keys.MAX_KEYS_PER_USER):
        agent_keys.memory_store().create(USER["id"], USER["email"], f"k{i}")
    resp = client.post("/v1/agent/keys", json={"name": "one too many"}, headers=_auth(SESSION_TOKEN))
    assert resp.status_code == 409


def test_x_api_key_header_accepted(client, api_key):
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"X-API-Key": api_key})
    assert resp.status_code == 200


# ── MCP protocol ──────────────────────────────────────────────────────────

def test_mcp_requires_auth(client):
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"].startswith("Bearer")
    assert rpc(client, "mlz_live_" + "x" * 43, "ping").status_code == 401


def test_mcp_initialize_negotiates_version(client, api_key):
    for requested, expected in (("2025-03-26", "2025-03-26"), ("1999-01-01", LATEST_PROTOCOL_VERSION)):
        body = rpc(client, api_key, "initialize", {
            "protocolVersion": requested, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"},
        }).get_json()
        result = body["result"]
        assert result["protocolVersion"] == expected
        assert result["capabilities"] == {"tools": {"listChanged": False}}
        assert result["serverInfo"]["name"] == "metalyzi"
        assert result["instructions"]


def test_mcp_notification_returns_202(client, api_key):
    resp = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=_auth(api_key))
    assert resp.status_code == 202
    assert resp.data == b""


def test_mcp_get_and_delete_not_allowed(client, api_key):
    assert client.get("/mcp", headers=_auth(api_key)).status_code == 405
    assert client.delete("/mcp", headers=_auth(api_key)).status_code == 405


def test_mcp_tools_list_has_valid_schemas(client, api_key):
    jsonschema = pytest.importorskip("jsonschema")
    tools = rpc(client, api_key, "tools/list").get_json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"calculate_deal", "analyse_deal", "extract_listing", "calculate_stamp_duty",
            "check_licensing", "save_deal"} <= names
    for tool in tools:
        assert tool["description"] and tool["inputSchema"]["type"] == "object"
        jsonschema.Draft202012Validator.check_schema(tool["inputSchema"])
        assert set(tool["annotations"]) >= {"readOnlyHint", "openWorldHint"}


def test_mcp_calculate_deal(client, api_key):
    body = rpc(client, api_key, "tools/call", {
        "name": "calculate_deal",
        "arguments": {"purchasePrice": 150000, "monthlyRent": 950, "postcode": "m146lt", "bedrooms": 3},
    }, headers={"MCP-Protocol-Version": "2025-06-18"}).get_json()
    result = body["result"]
    assert result["isError"] is False
    data = result["structuredContent"]
    assert json.loads(result["content"][0]["text"]) == data
    assert data["deal_type"] == "BTL"
    assert data["postcode"] == "M14 6LT"
    for key in ("monthly_cashflow", "gross_yield", "deal_score", "stamp_duty", "five_year_projection"):
        assert key in data


def test_mcp_older_protocol_has_no_structured_content(client, api_key):
    body = rpc(client, api_key, "tools/call", {
        "name": "calculate_stamp_duty", "arguments": {"purchasePrice": 250000},
    }, headers={"MCP-Protocol-Version": "2025-03-26"}).get_json()
    assert "structuredContent" not in body["result"]
    assert json.loads(body["result"]["content"][0]["text"])["stampDuty"] == 15000


@pytest.mark.parametrize("strategy,metric_key", [
    ("HMO", "monthly_cashflow"),
    ("BRRRR", "brr_metrics"),
    ("FLIP", "flip_metrics"),
    ("R2SA", "r2sa_metrics"),
    ("DEVELOPMENT", "dev_metrics"),
])
def test_calculate_deal_strategies(client, api_key, strategy, metric_key):
    args = {
        "strategy": strategy, "purchasePrice": 200000, "monthlyRent": 1500,
        "roomCount": 5, "avgRoomRate": 550, "refurbCosts": 30000, "arv": 260000,
        "saNightlyRate": 90, "saOccupancyRate": 70, "gdv": 900000, "buildCost": 400000, "units": 4,
    }
    result = rpc(client, api_key, "tools/call", {"name": "calculate_deal", "arguments": args}).get_json()["result"]
    assert result["isError"] is False, result
    assert result["structuredContent"].get(metric_key) is not None


def test_mcp_tool_validation_error_is_tool_result(client, api_key):
    result = rpc(client, api_key, "tools/call", {
        "name": "calculate_deal", "arguments": {"purchasePrice": "lots"},
    }).get_json()["result"]
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"])["error"] == "validation_error"

    result = rpc(client, api_key, "tools/call", {
        "name": "calculate_deal", "arguments": {"purchasePrice": 100000, "strategy": "TIMESHARE"},
    }).get_json()["result"]
    assert result["isError"] is True


def test_mcp_protocol_errors(client, api_key):
    assert rpc(client, api_key, "tools/call", {"name": "nope"}).get_json()["error"]["code"] == -32602
    assert rpc(client, api_key, "tools/call", {"name": "calculate_deal", "arguments": [1]}).get_json()["error"]["code"] == -32602
    assert rpc(client, api_key, "sampling/createMessage").get_json()["error"]["code"] == -32601

    resp = client.post("/mcp", data="{not json", content_type="application/json", headers=_auth(api_key))
    assert resp.get_json()["error"]["code"] == -32700

    resp = rpc(client, api_key, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
    assert resp.status_code == 400


def test_mcp_batch(client, api_key):
    resp = client.post("/mcp", json=[
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ], headers=_auth(api_key))
    body = resp.get_json()
    assert [r["id"] for r in body] == [1, 2]


def test_mcp_alias_route(client, api_key):
    resp = client.post("/v1/agent/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "ping"}, headers=_auth(api_key))
    assert resp.get_json() == {"jsonrpc": "2.0", "id": 7, "result": {}}


def test_session_token_can_call_tools(client):
    result = rpc(client, SESSION_TOKEN, "tools/call", {
        "name": "calculate_stamp_duty", "arguments": {"purchasePrice": 300000, "buyerType": "first-time"},
    }).get_json()["result"]
    assert result["structuredContent"]["stampDuty"] == 0


# ── REST ──────────────────────────────────────────────────────────────────

def test_discovery_and_catalogue_are_public(client):
    disc = client.get("/v1/agent").get_json()
    assert disc["mcp"]["url"].endswith("/mcp")
    assert "calculate_deal" in disc["tools"]
    tools = client.get("/v1/agent/tools").get_json()["tools"]
    assert any(t["name"] == "analyse_deal" and t["premium"] for t in tools)


def test_openapi_spec(client):
    spec = client.get("/v1/agent/openapi.json", headers={"X-Forwarded-Proto": "https"}).get_json()
    assert spec["openapi"].startswith("3.1")
    assert spec["servers"][0]["url"].startswith("https://")
    ops = {p["post"]["operationId"] for p in spec["paths"].values()}
    assert ops == {t.name for t in agent_tools.TOOLS}
    assert spec["paths"]["/v1/agent/tools/save_deal"]["post"]["x-openai-isConsequential"] is True


def test_rest_invoke(client, api_key):
    resp = client.post("/v1/agent/tools/calculate_stamp_duty", json={"purchasePrice": 500000}, headers=_auth(api_key))
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True and body["result"]["stampDuty"] == 40000


def test_rest_errors(client, api_key):
    assert client.post("/v1/agent/tools/calculate_stamp_duty", json={"purchasePrice": 1}).status_code == 401
    assert client.post("/v1/agent/tools/nope", json={}, headers=_auth(api_key)).status_code == 404
    resp = client.post("/v1/agent/tools/calculate_stamp_duty", json=[1, 2], headers=_auth(api_key))
    assert resp.status_code == 400
    resp = client.post("/v1/agent/tools/calculate_stamp_duty", json={}, headers=_auth(api_key))
    assert resp.status_code == 400 and resp.get_json()["error"]["code"] == "validation_error"


def test_save_deal_returns_link_and_is_idempotent(client, api_key):
    args = {"address": "42 Oakfield Avenue, Manchester", "postcode": "M14 6LT", "purchasePrice": 185000,
            "monthlyRent": 950, "strategy": "HMO", "idempotencyKey": "agent:test:1"}
    first = client.post("/v1/agent/tools/save_deal", json=args, headers=_auth(api_key)).get_json()["result"]
    assert first["status"] == "created"
    assert first["url"].startswith("https://metalyzi.co.uk/analyse?dealId=")
    assert "strategy=hmo" in first["url"]
    again = client.post("/v1/agent/tools/save_deal", json=args, headers=_auth(api_key)).get_json()["result"]
    assert again["status"] == "existing" and again["dealId"] == first["dealId"]


def test_ltd_vs_personal(client, api_key):
    resp = client.post("/v1/agent/tools/compare_ltd_vs_personal", json={
        "property": {"purchasePrice": 200000, "monthlyRent": 1200},
        "landlord": {"otherNonSavingsIncome": 60000},
    }, headers=_auth(api_key))
    assert resp.status_code == 200
    assert resp.get_json()["result"]["ratePack"]["id"]


def test_check_licensing_tool(client, api_key, monkeypatch, app_module):
    monkeypatch.setenv("LICENSING_CHECKER_V1", "true")
    monkeypatch.setattr("licensing.geo._default_fetch", lambda url: {
        "status": 200,
        "result": {
            "postcode": "M14 6LT", "quality": 1, "longitude": -2.221744, "latitude": 53.444792,
            "country": "England", "region": "North West", "admin_district": "Manchester",
            "admin_ward": "Fallowfield", "outcode": "M14", "incode": "6LT",
            "codes": {"admin_district": "E08000003"},
        },
    })
    monkeypatch.setattr("licensing.article4._default_fetch", lambda url, params: {"entities": [], "count": 0})
    monkeypatch.setattr(app_module, "check_article_4", lambda postcode, **kw: {
        "is_article_4": False, "known": True, "council": "Manchester City Council", "note": "",
    }, raising=False)
    resp = client.post("/v1/agent/tools/check_licensing", json={"postcode": "M14 6LT", "occupants": 5, "households": 5},
                       headers=_auth(api_key))
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["result"]["ok"] is True

    resp = client.post("/v1/agent/tools/check_licensing", json={"postcode": "not a postcode"}, headers=_auth(api_key))
    assert resp.status_code == 400


# ── Limits & gating ───────────────────────────────────────────────────────

def test_per_tool_rate_limit(client, api_key, monkeypatch):
    tool = agent_tools.get_tool("calculate_stamp_duty")
    monkeypatch.setattr(tool, "rate_limit", "2 per minute")
    statuses = [
        client.post("/v1/agent/tools/calculate_stamp_duty", json={"purchasePrice": 100000}, headers=_auth(api_key)).status_code
        for _ in range(3)
    ]
    assert statuses == [200, 200, 429]
    # The limit is per key, so another key is unaffected.
    _, other = agent_keys.memory_store().create(USER["id"], USER["email"], "second")
    assert client.post("/v1/agent/tools/calculate_stamp_duty", json={"purchasePrice": 100000},
                       headers=_auth(other)).status_code == 200


def test_premium_tools_respect_subscription_gate(client, api_key, monkeypatch, app_module):
    monkeypatch.setenv("REQUIRE_SUBSCRIPTION", "true")
    monkeypatch.setattr(app_module, "check_subscription", lambda email: False)
    resp = client.post("/v1/agent/tools/extract_listing", json={"url": "https://www.rightmove.co.uk/properties/1"},
                       headers=_auth(api_key))
    assert resp.status_code == 402
    assert resp.get_json()["error"]["code"] == "subscription_required"
    # Non-premium tools stay available.
    assert client.post("/v1/agent/tools/calculate_stamp_duty", json={"purchasePrice": 100000},
                       headers=_auth(api_key)).status_code == 200


def test_agent_api_can_be_disabled(client, api_key, monkeypatch):
    monkeypatch.setenv("AGENT_API_ENABLED", "false")
    assert client.get("/v1/agent").status_code == 404
    assert rpc(client, api_key, "ping").status_code == 404
