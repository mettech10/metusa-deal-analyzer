"""
Agent tool registry — the single source of truth for the MCP server and the
REST/OpenAPI surface.

Each tool wraps an existing Metalyzi capability. Where the logic lives inside
a Flask view (most of app.py), the tool calls that view in-process with the
rate-limit decorator unwrapped, so agents get exactly the numbers the web app
shows. Agent-level rate limits are applied per API key instead (see routes).
"""
from __future__ import annotations

import inspect
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from agent_api.auth import Principal

APP_BASE_URL = (os.environ.get("PUBLIC_APP_URL") or "https://metalyzi.co.uk").rstrip("/")

UK_POSTCODE_PATTERN = r"^[A-Za-z]{1,2}[0-9][0-9A-Za-z]?\s*[0-9][A-Za-z]{2}$"
_POSTCODE_RE = re.compile(UK_POSTCODE_PATTERN)

STRATEGIES = ["BTL", "HMO", "BRRRR", "FLIP", "R2SA", "DEVELOPMENT"]
_STRATEGY_TO_DEAL_TYPE = {
    "BTL": "BTL",
    "HMO": "HMO",
    "BRRRR": "BRR",
    "BRR": "BRR",
    "FLIP": "FLIP",
    "R2SA": "R2SA",
    "SA": "R2SA",
    "DEVELOPMENT": "DEV",
    "DEV": "DEV",
}


class ToolError(Exception):
    """A failure the agent should see (MCP isError=true / REST 4xx-5xx)."""

    def __init__(self, message: str, code: str = "tool_error", status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass
class ToolContext:
    app: Any
    principal: Principal
    deps: dict = field(default_factory=dict)

    def call_view(self, endpoint: str, body: dict, headers: Optional[dict] = None) -> dict:
        """Invoke an existing Flask view in-process and return its JSON body.

        The view is unwrapped (inspect.unwrap) so the per-IP web limiter is
        bypassed — agent calls are limited per key by the agent routes.
        """
        view = self.app.view_functions.get(endpoint)
        if view is None:
            raise ToolError("This tool is not available on this server", "tool_unavailable", 503)
        rule = next(self.app.url_map.iter_rules(endpoint), None)
        path = rule.rule if rule is not None else "/"
        req_headers = {"X-Agent-Api": "1"}
        if self.principal.email:
            req_headers["X-User-Email"] = self.principal.email
        req_headers.update(headers or {})
        with self.app.test_request_context(path, method="POST", json=body, headers=req_headers):
            rv = inspect.unwrap(view)()
            resp = self.app.make_response(rv)
        data = resp.get_json(silent=True)
        if resp.status_code >= 400 or data is None:
            message = "Request failed"
            if isinstance(data, dict):
                err = data.get("error")
                message = (
                    data.get("message")
                    or (err.get("message") if isinstance(err, dict) else err)
                    or message
                )
            raise ToolError(str(message), "upstream_error", resp.status_code if resp.status_code >= 400 else 502)
        return data


@dataclass
class Tool:
    name: str
    title: str
    description: str
    input_schema: dict
    handler: Callable[[dict, ToolContext], Any]
    read_only: bool = True
    # Calls external paid services (scrapers / LLMs) — subscription-gated and
    # given a tighter per-key limit.
    premium: bool = False
    rate_limit: Optional[str] = None

    def mcp_definition(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": False,
                "idempotentHint": self.read_only,
                "openWorldHint": self.premium,
            },
        }


# ── Argument helpers ──────────────────────────────────────────────────────

def _require_postcode(args: dict, field_name: str = "postcode") -> str:
    raw = str(args.get(field_name) or "").strip().upper()
    if not raw:
        raise ToolError(f"{field_name} is required", "validation_error")
    if not _POSTCODE_RE.match(raw):
        raise ToolError(f"{field_name} must be a valid UK postcode (e.g. M14 6LT)", "validation_error")
    compact = raw.replace(" ", "")
    return f"{compact[:-3]} {compact[-3:]}"


def _number(args: dict, key: str, *, required: bool = False, minimum: float = 0,
            maximum: float = 1e9) -> Optional[float]:
    value = args.get(key)
    if value is None or value == "":
        if required:
            raise ToolError(f"{key} is required", "validation_error")
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a number", "validation_error")
    if num < minimum or num > maximum:
        raise ToolError(f"{key} must be between {minimum:g} and {maximum:g}", "validation_error")
    return num


def deal_payload(args: dict) -> dict:
    """Map agent-friendly deal args onto the analyser's form payload."""
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object", "validation_error")
    payload = {k: v for k, v in args.items() if v is not None and k != "strategy"}
    strategy = str(args.get("strategy") or "BTL").strip().upper()
    deal_type = _STRATEGY_TO_DEAL_TYPE.get(strategy)
    if not deal_type:
        raise ToolError(f"strategy must be one of {', '.join(STRATEGIES)}", "validation_error")
    payload["dealType"] = deal_type
    price = _number(args, "purchasePrice", required=deal_type != "R2SA", maximum=50_000_000)
    payload["purchasePrice"] = price if price is not None else 0
    payload.setdefault("address", "Unknown Address")
    postcode = str(args.get("postcode") or "").strip()
    if postcode:
        payload["postcode"] = _require_postcode(args)
    else:
        payload["postcode"] = ""
    if len(str(payload)) > 10_000:
        raise ToolError("Request too large", "validation_error", 413)
    return payload


# ── Shared schemas ────────────────────────────────────────────────────────

_POSTCODE_PROP = {
    "type": "string",
    "description": "UK postcode, e.g. 'M14 6LT'.",
    "pattern": UK_POSTCODE_PATTERN,
}

DEAL_SCHEMA = {
    "type": "object",
    "properties": {
        "strategy": {
            "type": "string",
            "enum": STRATEGIES,
            "default": "BTL",
            "description": "Investment strategy. BTL = buy-to-let, HMO = house in multiple occupation, "
                           "BRRRR = buy/refurb/refinance, FLIP = buy-refurb-sell, R2SA = rent-to-serviced-"
                           "accommodation, DEVELOPMENT = ground-up/conversion.",
        },
        "purchasePrice": {"type": "number", "minimum": 0, "description": "Purchase price in GBP. Required except for R2SA."},
        "monthlyRent": {"type": "number", "minimum": 0, "description": "Expected rent, GBP per calendar month. Estimated at 0.5% of price/month if omitted."},
        "address": {"type": "string", "description": "Property address."},
        "postcode": _POSTCODE_PROP,
        "bedrooms": {"type": "integer", "minimum": 0, "maximum": 30},
        "propertyType": {"type": "string", "description": "e.g. terraced, semi-detached, detached, flat."},
        "purchaseType": {"type": "string", "enum": ["mortgage", "cash", "bridging"], "default": "mortgage"},
        "buyerType": {"type": "string", "enum": ["additional", "first-time", "standard"], "default": "additional",
                      "description": "SDLT treatment. 'additional' applies the 5% surcharge."},
        "deposit": {"type": "number", "minimum": 0, "maximum": 100, "default": 25, "description": "Deposit as % of price."},
        "interestRate": {"type": "number", "minimum": 0, "maximum": 25, "default": 4.0, "description": "Mortgage interest rate, % per year."},
        "legalFees": {"type": "number", "minimum": 0, "default": 1500},
        "valuationFee": {"type": "number", "minimum": 0, "default": 500},
        "arrangementFee": {"type": "number", "minimum": 0, "default": 1995},
        "managementFeePercent": {"type": "number", "minimum": 0, "maximum": 50, "default": 10},
        "voidWeeks": {"type": "number", "minimum": 0, "maximum": 52, "default": 4},
        "insurance": {"type": "number", "minimum": 0, "description": "Annual insurance, GBP."},
        "maintenancePercent": {"type": "number", "minimum": 0, "maximum": 50},
        "groundRent": {"type": "number", "minimum": 0, "description": "Annual ground rent / service charge, GBP."},
        "refurbCosts": {"type": "number", "minimum": 0, "description": "BRRRR / FLIP refurbishment budget, GBP."},
        "arv": {"type": "number", "minimum": 0, "description": "BRRRR / FLIP after-repair value, GBP."},
        "roomCount": {"type": "integer", "minimum": 0, "maximum": 30, "description": "HMO lettable rooms."},
        "avgRoomRate": {"type": "number", "minimum": 0, "description": "HMO average rent per room, GBP pcm."},
        "bills": {"type": "number", "minimum": 0, "description": "HMO / R2SA monthly bills, GBP."},
        "saNightlyRate": {"type": "number", "minimum": 0, "description": "R2SA nightly rate, GBP."},
        "saOccupancyRate": {"type": "number", "minimum": 0, "maximum": 100, "description": "R2SA occupancy, %."},
        "saSetupCosts": {"type": "number", "minimum": 0},
        "saPlatformFeePercent": {"type": "number", "minimum": 0, "maximum": 50},
        "saCleaningCostPerStay": {"type": "number", "minimum": 0},
        "saAvgStaysPerMonth": {"type": "number", "minimum": 0},
        "bridgingMonthlyRate": {"type": "number", "minimum": 0, "maximum": 5},
        "bridgingTermMonths": {"type": "integer", "minimum": 1, "maximum": 36},
        "gdv": {"type": "number", "minimum": 0, "description": "DEVELOPMENT gross development value, GBP."},
        "buildCost": {"type": "number", "minimum": 0, "description": "DEVELOPMENT build cost, GBP."},
        "units": {"type": "integer", "minimum": 0, "description": "DEVELOPMENT number of units."},
    },
    "additionalProperties": True,
}


# ── Handlers ──────────────────────────────────────────────────────────────

def _calculate_deal(args: dict, ctx: ToolContext) -> dict:
    payload = deal_payload(args)
    if not payload["postcode"]:
        payload["postcode"] = "N/A"
    data = ctx.call_view("analyze", payload)
    return data.get("results") or data


def _analyse_deal(args: dict, ctx: ToolContext) -> dict:
    payload = deal_payload(args)
    data = ctx.call_view("ai_analyze", payload)
    data.pop("success", None)
    return data


def _extract_listing(args: dict, ctx: ToolContext) -> dict:
    url = str(args.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ToolError("url must be an http(s) listing URL", "validation_error")
    data = ctx.call_view("extract_url", {"url": url})
    return data.get("data") or data


def _stamp_duty(args: dict, ctx: ToolContext) -> dict:
    price = _number(args, "purchasePrice", required=True, maximum=50_000_000)
    buyer = str(args.get("buyerType") or "additional").lower()
    if buyer not in ("additional", "first-time", "standard"):
        raise ToolError("buyerType must be additional, first-time or standard", "validation_error")
    calc = ctx.deps.get("calculate_stamp_duty")
    if calc is None:
        raise ToolError("Stamp duty calculator unavailable", "tool_unavailable", 503)
    sdlt = float(calc(price, second_property=buyer == "additional", first_time_buyer=buyer == "first-time"))
    return {
        "purchasePrice": price,
        "buyerType": buyer,
        "stampDuty": round(sdlt, 2),
        "effectiveRatePercent": round(sdlt / price * 100, 3) if price else 0,
        "jurisdiction": "England & Northern Ireland (SDLT, rates from 1 April 2025)",
        "note": "Additional-property rates include the 5% surcharge. Does not cover LBTT (Scotland) or LTT (Wales).",
    }


def _check_licensing(args: dict, ctx: ToolContext) -> dict:
    body = dict(args)
    body["postcode"] = _require_postcode(args)
    return ctx.call_view("v1_licensing_check", body)


def _sold_prices(args: dict, ctx: ToolContext) -> dict:
    body = {k: v for k, v in args.items() if v is not None}
    body["postcode"] = _require_postcode(args)
    data = ctx.call_view("get_sold_prices", body)
    data.pop("success", None)
    return data


def _rental_comparables(args: dict, ctx: ToolContext) -> dict:
    body = {k: v for k, v in args.items() if v is not None}
    body["postcode"] = _require_postcode(args)
    data = ctx.call_view("get_rental_comparables", body)
    data.pop("success", None)
    return data


def _crime(args: dict, ctx: ToolContext) -> dict:
    data = ctx.call_view("get_crime_data", {"postcode": _require_postcode(args)})
    data.pop("success", None)
    return data


def _area(args: dict, ctx: ToolContext) -> dict:
    strategy = str(args.get("strategy") or "BTL").upper()
    body = {
        "postcode": _require_postcode(args),
        "strategy": _STRATEGY_TO_DEAL_TYPE.get(strategy, "BTL"),
        "dealData": args.get("dealData") or {},
    }
    data = ctx.call_view("area_analysis", body)
    data.pop("success", None)
    return data


def _sensitivity(args: dict, ctx: ToolContext) -> dict:
    payload = deal_payload(args)
    for src, dest in (
        ("mortgageRate", "override_mortgage_rate"),
        ("rent", "override_monthly_rent"),
        ("vacancyRate", "override_vacancy_rate"),
        ("price", "override_purchase_price"),
    ):
        value = (args.get("overrides") or {}).get(src)
        if value is not None:
            payload[dest] = value
    payload.pop("overrides", None)
    data = ctx.call_view("sensitivity_analysis", payload)
    data.pop("success", None)
    return data


def _ltd_vs_personal(args: dict, ctx: ToolContext) -> dict:
    from ltd_co.engine import dispatch
    from ltd_co.rates import RatePackError

    try:
        return dispatch("compare", dict(args))
    except RatePackError as exc:
        raise ToolError(str(exc), "validation_error")
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise ToolError(f"Invalid input: {exc}", "validation_error")


def _save_deal(args: dict, ctx: ToolContext) -> dict:
    import deals_api

    rent = _number(args, "monthlyRent", required=True, minimum=1, maximum=100_000)
    strategy = str(args.get("strategy") or "BTL").upper()
    if strategy not in STRATEGIES:
        raise ToolError(f"strategy must be one of {', '.join(STRATEGIES)}", "validation_error")
    listing = {
        "address": args.get("address"),
        "postcode": args.get("postcode"),
        "listingUrl": args.get("listingUrl"),
        "priceGbp": args.get("purchasePrice"),
        "bedrooms": args.get("bedrooms"),
        "propertyType": args.get("propertyType"),
        "rentPcmGbp": rent,
    }
    body = {
        "source": "screener",
        "schemaVersion": 1,
        "strategyHint": strategy,
        "listing": {k: v for k, v in listing.items() if v is not None},
    }
    try:
        payload, status = deals_api.create_screener_deal(
            user_id=ctx.principal.user_id,
            body=body,
            idempotency_header=args.get("idempotencyKey"),
        )
    except deals_api.DealValidationError as exc:
        raise ToolError(exc.message, "validation_error")
    payload["url"] = f"{APP_BASE_URL}{payload['deepLinkPath']}"
    return payload


# ── Registry ──────────────────────────────────────────────────────────────

TOOLS: list[Tool] = [
    Tool(
        name="calculate_deal",
        title="Calculate deal metrics",
        description=(
            "Run Metalyzi's deterministic UK property deal calculator (no AI, fast). Returns stamp duty, "
            "total cash needed, mortgage payment, monthly cashflow, gross/net yield, cash-on-cash ROI, "
            "a 0-100 deal score with breakdown, risk flags, a 5-year projection and strategy-specific "
            "metrics (BRRRR refinance, flip profit, HMO rooms, R2SA, development appraisal). "
            "Use this for quick numbers and for comparing scenarios."
        ),
        input_schema=DEAL_SCHEMA,
        handler=_calculate_deal,
    ),
    Tool(
        name="analyse_deal",
        title="Full AI deal analysis",
        description=(
            "Full Metalyzi analysis: everything calculate_deal returns plus live market data "
            "(PropertyData / Land Registry), sold and rental comparables, and an AI verdict "
            "(PROCEED / REVIEW / AVOID) with strengths, risks and next steps. Slower (10-40s) and "
            "rate-limited; prefer calculate_deal when only the numbers are needed. Include the postcode "
            "for market data."
        ),
        input_schema=DEAL_SCHEMA,
        handler=_analyse_deal,
        premium=True,
        rate_limit="10 per minute;200 per day",
    ),
    Tool(
        name="extract_listing",
        title="Extract property listing",
        description=(
            "Extract property details (price, address, postcode, bedrooms, property type, tenure, "
            "floor area, description) from a Rightmove, Zoopla, OnTheMarket or SpareRoom listing URL. "
            "Feed the result into calculate_deal or analyse_deal."
        ),
        input_schema={
            "type": "object",
            "properties": {"url": {"type": "string", "format": "uri", "description": "Listing URL."}},
            "required": ["url"],
            "additionalProperties": False,
        },
        handler=_extract_listing,
        premium=True,
        rate_limit="10 per minute;200 per day",
    ),
    Tool(
        name="calculate_stamp_duty",
        title="Calculate stamp duty (SDLT)",
        description="Calculate England & NI Stamp Duty Land Tax for a residential purchase, including the 5% additional-property surcharge.",
        input_schema={
            "type": "object",
            "properties": {
                "purchasePrice": {"type": "number", "minimum": 0},
                "buyerType": {"type": "string", "enum": ["additional", "first-time", "standard"], "default": "additional"},
            },
            "required": ["purchasePrice"],
            "additionalProperties": False,
        },
        handler=_stamp_duty,
    ),
    Tool(
        name="check_licensing",
        title="Check HMO licensing & Article 4",
        description=(
            "Check England property licensing for a postcode: mandatory HMO licensing, additional and "
            "selective licensing schemes, and Article 4 directions. Add occupancy details for an HMO "
            "verdict. Results include source freshness and a disclaimer — always verify with the council."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "postcode": _POSTCODE_PROP,
                "occupants": {"type": "integer", "minimum": 0, "maximum": 50},
                "households": {"type": "integer", "minimum": 0, "maximum": 50},
                "sharing_amenities": {"type": "boolean"},
                "conversion_from_c3": {"type": "boolean", "description": "Converting a single dwelling (C3) to an HMO (C4)."},
                "purpose_built_flat": {"type": "boolean"},
                "intended_use": {"type": "string", "description": "e.g. hmo, btl, sa."},
            },
            "required": ["postcode"],
            "additionalProperties": True,
        },
        handler=_check_licensing,
    ),
    Tool(
        name="get_sold_prices",
        title="Get sold prices",
        description="Recent HM Land Registry sold prices near a postcode, optionally filtered by property type and bedrooms.",
        input_schema={
            "type": "object",
            "properties": {
                "postcode": _POSTCODE_PROP,
                "propertyType": {"type": "string", "description": "house or flat"},
                "propertyTypeDetail": {"type": "string", "description": "terraced, semi-detached, detached, flat"},
                "tenureType": {"type": "string", "enum": ["freehold", "leasehold"]},
                "bedrooms": {"type": "integer", "minimum": 0, "maximum": 30},
            },
            "required": ["postcode"],
            "additionalProperties": False,
        },
        handler=_sold_prices,
    ),
    Tool(
        name="get_rental_comparables",
        title="Get rental comparables",
        description="Current rental listings and estimated market rent near a postcode for a given bedroom count and strategy.",
        input_schema={
            "type": "object",
            "properties": {
                "postcode": _POSTCODE_PROP,
                "bedrooms": {"type": "integer", "minimum": 0, "maximum": 30, "default": 3},
                "propertyType": {"type": "string", "description": "house or flat"},
                "propertyTypeDetail": {"type": "string"},
                "strategy": {"type": "string", "enum": ["btl", "brr", "r2sa"], "default": "btl"},
            },
            "required": ["postcode"],
            "additionalProperties": False,
        },
        handler=_rental_comparables,
        premium=True,
        rate_limit="20 per minute;300 per day",
    ),
    Tool(
        name="get_crime_stats",
        title="Get crime statistics",
        description="Street-level crime statistics around a postcode (data.police.uk), with category breakdown.",
        input_schema={
            "type": "object",
            "properties": {"postcode": _POSTCODE_PROP},
            "required": ["postcode"],
            "additionalProperties": False,
        },
        handler=_crime,
    ),
    Tool(
        name="get_area_analysis",
        title="Area analysis",
        description="AI area report for a postcode and strategy: demand drivers, demographics, transport, regeneration, risks.",
        input_schema={
            "type": "object",
            "properties": {
                "postcode": _POSTCODE_PROP,
                "strategy": {"type": "string", "enum": STRATEGIES, "default": "BTL"},
                "dealData": {"type": "object", "description": "Optional deal fields for context.", "additionalProperties": True},
            },
            "required": ["postcode"],
            "additionalProperties": False,
        },
        handler=_area,
        premium=True,
        rate_limit="10 per minute;200 per day",
    ),
    Tool(
        name="run_sensitivity_analysis",
        title="Sensitivity / what-if analysis",
        description=(
            "Recalculate a deal under stressed assumptions (mortgage rate, rent, vacancy, price) and "
            "return the resulting score, cashflow, yields and verdict. Pure calculation, fast."
        ),
        input_schema={
            **DEAL_SCHEMA,
            "properties": {
                **DEAL_SCHEMA["properties"],
                "overrides": {
                    "type": "object",
                    "properties": {
                        "mortgageRate": {"type": "number", "description": "% per year"},
                        "rent": {"type": "number", "description": "GBP pcm"},
                        "vacancyRate": {"type": "number", "description": "% of annual rent lost to voids"},
                        "price": {"type": "number", "description": "GBP"},
                    },
                    "additionalProperties": False,
                },
            },
        },
        handler=_sensitivity,
    ),
    Tool(
        name="compare_ltd_vs_personal",
        title="Ltd company vs personal ownership",
        description=(
            "Compare holding a rental in a limited company vs personally over a horizon (Section 24, "
            "corporation tax, dividend extraction, SDLT) using a pinned UK rate pack. Illustrative, not tax advice."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "property": {
                    "type": "object",
                    "properties": {
                        "purchasePrice": {"type": "number"},
                        "monthlyRent": {"type": "number"},
                        "annualRent": {"type": "number"},
                        "annualOperatingExpenses": {"type": "number"},
                        "legalFees": {"type": "number"},
                        "otherPurchaseCosts": {"type": "number"},
                    },
                    "required": ["purchasePrice"],
                },
                "financing": {
                    "type": "object",
                    "properties": {
                        "ltv": {"type": "number", "description": "e.g. 0.75"},
                        "personalInterestRate": {"type": "number", "description": "e.g. 0.045"},
                        "companyInterestRate": {"type": "number", "description": "e.g. 0.055"},
                    },
                },
                "landlord": {
                    "type": "object",
                    "properties": {"otherNonSavingsIncome": {"type": "number", "description": "Salary etc., GBP/yr"}},
                },
                "company": {"type": "object", "additionalProperties": True},
                "growth": {
                    "type": "object",
                    "properties": {"rentGrowth": {"type": "number"}, "expenseGrowth": {"type": "number"}},
                },
                "horizonYears": {"type": "integer", "minimum": 1, "maximum": 40, "default": 10},
            },
            "required": ["property"],
            "additionalProperties": True,
        },
        handler=_ltd_vs_personal,
    ),
    Tool(
        name="save_deal",
        title="Save deal to Metalyzi",
        description=(
            "Save a deal to the user's Metalyzi account and return a link that opens it in the Metalyzi "
            "analyser. Re-sending the same idempotencyKey (or the same listingUrl) returns the existing deal."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "strategy": {"type": "string", "enum": STRATEGIES, "default": "BTL"},
                "address": {"type": "string"},
                "postcode": _POSTCODE_PROP,
                "listingUrl": {"type": "string", "format": "uri"},
                "purchasePrice": {"type": "number", "minimum": 0},
                "monthlyRent": {"type": "number", "minimum": 1},
                "bedrooms": {"type": "integer", "minimum": 0},
                "propertyType": {"type": "string"},
                "idempotencyKey": {"type": "string", "maxLength": 200},
            },
            "required": ["monthlyRent"],
            "additionalProperties": False,
        },
        handler=_save_deal,
        read_only=False,
        rate_limit="20 per minute;500 per day",
    ),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def get_tool(name: str) -> Optional[Tool]:
    return TOOLS_BY_NAME.get(name)
