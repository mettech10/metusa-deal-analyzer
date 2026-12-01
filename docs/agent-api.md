# Metalyzi Agent API — MCP server + REST

Lets AI agents use Metalyzi: Claude (Desktop, Code, claude.ai), ChatGPT,
Cursor, LangChain, n8n, Zapier, or your own code.

There are two ways in, and both use the same tools:

| | Endpoint | Best for |
|---|---|---|
| **MCP** (Model Context Protocol) | `POST /mcp` | Claude, Cursor, Windsurf, VS Code, any MCP client |
| **REST + OpenAPI** | `POST /v1/agent/tools/{name}` · spec at `GET /v1/agent/openapi.json` | ChatGPT Actions, LangChain, n8n, Zapier, scripts |

Code: `agent_api/` (Flask). Tests: `tests/test_agent_api.py`.

## 1. Get an API key

Signed-in users create keys at **metalyzi.co.uk/settings/api-keys**. Keys
look like `mlz_live_…`. The full key is shown once, and only its SHA-256 hash
is stored. A user can have up to 10 active keys. Revoking a key takes effect
within about a minute (straight away on the worker that handled the revoke).

Send the key with every request:

```
Authorization: Bearer mlz_live_...
```

(`X-API-Key: mlz_live_...` also works.) A signed-in user's Supabase access
token is accepted too, which is how the web app works. API keys **cannot**
create or revoke keys.

## 2. Connect an agent

Replace `BACKEND` with the Flask service URL, e.g.
`https://metusa-deal-analyzer.onrender.com` (or `api.metalyzi.co.uk` once a
custom domain is pointed at Render).

**Claude Code**

```bash
claude mcp add --transport http metalyzi https://BACKEND/mcp \
  --header "Authorization: Bearer mlz_live_..."
```

**Cursor / Windsurf / VS Code / Claude Desktop** (`mcp.json` or the client's MCP settings)

```json
{
  "mcpServers": {
    "metalyzi": {
      "type": "http",
      "url": "https://BACKEND/mcp",
      "headers": { "Authorization": "Bearer mlz_live_..." }
    }
  }
}
```

If a client only speaks stdio (older Claude Desktop builds), bridge it:
`npx -y mcp-remote https://BACKEND/mcp --header "Authorization: Bearer mlz_live_..."`.

**ChatGPT (Custom GPT Actions)**: import `https://BACKEND/v1/agent/openapi.json`,
then set Authentication → API Key → Bearer.

**Plain HTTP**

```bash
curl -X POST https://BACKEND/v1/agent/tools/calculate_deal \
  -H "Authorization: Bearer $METALYZI_KEY" \
  -H "Content-Type: application/json" \
  -d '{"strategy":"BTL","purchasePrice":185000,"monthlyRent":950,"postcode":"M14 6LT","bedrooms":3}'
# → {"ok": true, "tool": "calculate_deal", "result": {...}}
```

Errors: `{"ok": false, "error": {"code": "...", "message": "..."}}` with the
matching HTTP status (400 validation, 401 auth, 402 subscription, 404 unknown
tool, 429 rate limit, 5xx upstream).

## 3. Tools

| Tool | What it does | Premium |
|---|---|---|
| `calculate_deal` | Deterministic deal calculator (BTL, HMO, BRRRR, FLIP, R2SA, DEVELOPMENT): SDLT, cash needed, mortgage, cashflow, yields, ROI, 0–100 score, risk flags, 5-year projection | |
| `analyse_deal` | All of the above plus market data, comparables and an AI verdict (PROCEED/REVIEW/AVOID). Takes 10–40s | ✓ |
| `extract_listing` | Rightmove / Zoopla / OnTheMarket / SpareRoom URL → property details | ✓ |
| `calculate_stamp_duty` | England & NI SDLT (additional / first-time / standard) | |
| `check_licensing` | Mandatory, additional and selective HMO licensing, plus Article 4 | |
| `get_sold_prices` | Land Registry sold prices near a postcode | |
| `get_rental_comparables` | Rental listings and estimated market rent | ✓ |
| `get_crime_stats` | data.police.uk crime around a postcode | |
| `get_area_analysis` | AI area report for a postcode and strategy | ✓ |
| `run_sensitivity_analysis` | Stress-test rate, rent, vacancy and price | |
| `compare_ltd_vs_personal` | Ltd company vs personal ownership (Section 24, CT, dividends) | |
| `save_deal` | Save to the user's account and return a `metalyzi.co.uk/analyse?dealId=…` link | |

`GET /v1/agent/tools` returns each tool's JSON Schema. Money is in GBP, rent
is per calendar month, and rates are percentages unless a field says
otherwise. Most tools wrap an existing Flask view and call it in-process, so
agents get the same numbers the web app shows.

## 4. Limits & gating

* Each tool has a limit per key: 60/min and 2,000/day by default. Tighter
  limits apply to the premium tools (e.g. `analyse_deal` 10/min, 200/day).
  The endpoint itself allows 240/min per credential. Limits use the same
  Redis storage as the rest of the app (`RATELIMIT_STORAGE_URI` /
  `REDIS_URL`).
* When `REQUIRE_SUBSCRIPTION=true`, the **premium** tools need an active
  subscription (checked against the key owner's email). Calls without one get
  402 `subscription_required`. The other tools stay available.
* Every call is logged as `[agent] tool=… user=… key=… outcome=… ms=…`.

## 5. MCP details

* Streamable HTTP transport, **stateless**: every POST gets a single JSON
  response. There is no SSE stream and no `Mcp-Session-Id`, so it scales
  across gunicorn workers without sticky sessions. `GET /mcp` returns 405,
  which the spec allows.
* Protocol versions: `2025-06-18` (with `structuredContent`), `2025-03-26`,
  `2024-11-05`.
* Methods: `initialize`, `ping`, `tools/list`, `tools/call`, plus empty
  `resources/list` / `prompts/list`. Notifications get 202. JSON-RPC batches
  are accepted.
* Tool failures come back as `isError: true` results, so the model can read
  them and correct itself. Protocol errors use JSON-RPC codes (-32602 for an
  unknown tool, -32601 for an unknown method).
* `/v1/agent/mcp` is an alias of `/mcp`.

Tested against the official MCP Python SDK client (initialize → tools/list →
tools/call).

## 6. Deploy checklist

1. Apply `supabase/migrations/20261201_agent_api_keys.sql`.
2. Flask (Render) needs `SUPABASE_URL` and `SUPABASE_SERVICE_KEY`. These are
   already set for `/v1/deals`. The key store refuses to use the anon key.
3. Optional env:
   * `AGENT_API_PUBLIC_URL`: public base URL used in the discovery doc and the
     OpenAPI `servers` field. If unset, it is derived from the request.
   * `PUBLIC_APP_URL`: base URL for `save_deal` links (default
     `https://metalyzi.co.uk`).
   * `AGENT_API_ENABLED=false`: kill switch. Every agent route returns 404.
4. Vercel: `NEXT_PUBLIC_AGENT_API_URL` is the backend URL shown on
   `/settings/api-keys` (defaults to the Render URL).
5. Capacity: production gunicorn runs 1 worker × 2 threads with a 180s
   timeout. `analyse_deal` and `extract_listing` hold a thread for 10–40s. If
   agent traffic grows, add workers or threads, or run a second Render service
   from the same repo just for `/mcp`.

## 7. Not in v1 (next steps)

* **OAuth 2.1** (MCP authorization spec). claude.ai and ChatGPT "connectors"
  added through their UIs need OAuth instead of a pasted bearer key. Supabase
  Auth can be the authorization server. Until then, use the header-based
  clients above.
* Compliance, MTD and portfolio tools (read the user's own data).
* Per-key scopes (e.g. read-only keys).
