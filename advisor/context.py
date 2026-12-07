"""Load one user's own analysis and pull out engine numbers.

The client sends a deal id. The id is only accepted when the row's user_id
matches the signed-in user. Service-role queries filter on both columns;
the row is checked again in Python so a bad query cannot leak another user.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from advisor.strategies import normalise_strategy

_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def is_uuid(value: object) -> bool:
    return isinstance(value, str) and bool(_UUID.match(value))


def parse_number(value: Any) -> float | None:
    """Parse an engine or form figure. Rejects blanks, booleans and non-finite numbers."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        return number
    if isinstance(value, str):
        cleaned = value.strip().replace("£", "").replace(",", "").replace("%", "")
        if cleaned.lower() in {"", "n/a", "na", "none", "null", "-"}:
            return None
        try:
            number = float(cleaned)
        except ValueError:
            return None
        if not math.isfinite(number):
            return None
        return number
    return None


def _first_number(*values: Any) -> float | None:
    for value in values:
        number = parse_number(value)
        if number is not None:
            return number
    return None


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _dig(blob: dict, *keys: str) -> Any:
    for key in keys:
        if key in blob and blob.get(key) not in (None, ""):
            return blob.get(key)
    return None


def saved_analysis_filters(user_id: str, deal_id: str) -> dict[str, str]:
    """PostgREST filters. Both id and user_id are required."""
    return {
        "id": f"eq.{deal_id}",
        "user_id": f"eq.{user_id}",
        "select": "*",
        "limit": "1",
    }


def screener_deal_filters(user_id: str, deal_id: str) -> dict[str, str]:
    return {
        "id": f"eq.{deal_id}",
        "user_id": f"eq.{user_id}",
        "select": "id,user_id,strategy,rent_pcm_gbp,listing,source,property_id,status,created_at",
        "limit": "1",
    }


def _owned(row: dict | None, user_id: str) -> dict | None:
    if not row:
        return None
    if str(row.get("user_id") or "") != str(user_id):
        return None
    return row


def _flatten_text(value: Any, skip_keys: set[str] | None = None, limit: int = 12_000) -> str:
    """String values from inputs, for stale-law scanning. Skips engine blobs."""
    skipped = skip_keys or set()
    parts: list[str] = []
    used = 0

    def walk(node: Any, key: str | None = None) -> None:
        nonlocal used
        if used >= limit:
            return
        if key in skipped:
            return
        if isinstance(node, str):
            parts.append(node)
            used += len(node)
        elif isinstance(node, dict):
            for child_key, child in node.items():
                if child_key in skipped:
                    continue
                walk(child, str(child_key))
        elif isinstance(node, list):
            for child in node[:40]:
                walk(child, key)

    walk(value)
    return "\n".join(parts)[:limit]


def _extract_engine(row: dict, form: dict, results: dict, backend: dict) -> dict[str, float | None]:
    fe = _as_dict(form.get("_frontendMetrics") or form.get("frontendMetrics"))
    return {
        "sdlt": _first_number(
            _dig(results, "stamp_duty", "sdlt", "sdltAmount", "sdlt_amount"),
            _dig(backend, "stamp_duty", "sdlt", "sdltAmount"),
            _dig(fe, "sdltAmount", "stampDuty", "stamp_duty"),
            _dig(form, "sdltAmount", "stampDuty", "stamp_duty"),
            row.get("stamp_duty"),
        ),
        "yield": _first_number(
            _dig(results, "gross_yield", "grossYield"),
            row.get("gross_yield"),
            _dig(fe, "grossYield", "gross_yield"),
            _dig(backend, "gross_yield", "grossYield"),
        ),
        "net_yield": _first_number(
            _dig(results, "net_yield", "netYield"),
            _dig(fe, "netYield", "net_yield"),
            _dig(backend, "net_yield", "netYield"),
        ),
        "cashflow_monthly": _first_number(
            _dig(results, "monthly_cashflow", "monthlyCashFlow"),
            row.get("monthly_cashflow"),
            _dig(fe, "monthlyCashFlow", "monthly_cashflow"),
            _dig(backend, "monthly_cashflow", "monthlyCashFlow"),
        ),
        "cashflow_annual": _first_number(
            row.get("annual_cashflow"),
            _dig(results, "annual_cashflow", "net_annual_income", "annualCashFlow"),
            _dig(fe, "annualCashFlow", "netAnnualIncome"),
            _dig(backend, "annual_cashflow", "net_annual_income"),
        ),
        "roi": _first_number(
            _dig(results, "cash_on_cash", "cashOnCashReturn", "roi"),
            _dig(fe, "cashOnCashReturn", "cash_on_cash", "roi"),
            _dig(backend, "cash_on_cash", "roi"),
        ),
        "score": _first_number(
            _dig(results, "deal_score", "dealScore"),
            row.get("deal_score"),
            _dig(fe, "dealScore", "deal_score"),
            _dig(backend, "deal_score", "dealScore"),
        ),
    }


def _signals(strategy: str | None, form: dict, results: dict, listing: dict, engine: dict) -> dict:
    brr = _as_dict(results.get("brr_metrics") or results.get("brrr_metrics"))
    fe_brr = _as_dict(form.get("_brrrrContext") or form.get("brrrrContext"))
    article = _as_dict(results.get("article_4") or form.get("article_4") or form.get("article4"))
    price = _first_number(
        form.get("purchasePrice"),
        form.get("purchase_price"),
        form.get("price"),
        form.get("priceGbp"),
        listing.get("priceGbp"),
        listing.get("price"),
        results.get("purchase_price"),
    )
    refurb = _first_number(
        form.get("refurbishmentBudget"),
        form.get("refurbCosts"),
        form.get("refurb"),
        form.get("refurb_costs"),
        listing.get("refurbGbp"),
    )
    legal = _first_number(form.get("legalFees"), form.get("legal_fees"), results.get("legal_fees"))
    end_value = _first_number(
        form.get("endValue"),
        form.get("arv"),
        form.get("gdv"),
        form.get("afterRepairValue"),
        brr.get("arv"),
        fe_brr.get("endValue"),
        fe_brr.get("gdv"),
        results.get("end_value"),
    )
    total_cost = _first_number(brr.get("total_investment"), fe_brr.get("totalCashInvested"))
    if total_cost is None and price is not None and strategy == "brrrr":
        parts = [price]
        if engine.get("sdlt") is not None:
            parts.append(float(engine["sdlt"]))
        if legal is not None:
            parts.append(legal)
        if refurb is not None:
            parts.append(refurb)
        # Only treat the sum as a refinance cost when refurb or an explicit total exists.
        if refurb is not None or brr or fe_brr:
            total_cost = sum(parts)

    comps = form.get("comparables") or form.get("soldComparables") or listing.get("comparables")
    comp_count = len(comps) if isinstance(comps, list) else None
    if comp_count is None:
        comp_count_raw = _first_number(form.get("comparableCount"), form.get("comparable_count"))
        comp_count = int(comp_count_raw) if comp_count_raw is not None else None

    occupants = _first_number(
        form.get("occupants"),
        form.get("occupierCount"),
        form.get("rooms"),
        listing.get("bedrooms"),
        form.get("bedrooms"),
    )
    return {
        "price": price,
        "market_value": _first_number(
            form.get("marketValue"),
            form.get("market_value"),
            form.get("mv"),
            results.get("market_value"),
        ),
        "end_value": end_value,
        "total_cost": total_cost,
        "refurb": refurb,
        "lease_years": _first_number(
            form.get("leaseYears"),
            form.get("lease_years"),
            form.get("yearsRemaining"),
            listing.get("leaseYears"),
        ),
        "tenure": form.get("tenure") or listing.get("tenure"),
        "licence_status": _dig(
            form, "hmoLicence", "hmo_licence", "licenceStatus", "licenseStatus", "licence",
        ),
        "article_4": article.get("is_article_4") if "is_article_4" in article else article.get("active"),
        "comparable_count": comp_count,
        "demand_ratio": _first_number(form.get("demandRatio"), form.get("demand_ratio"), form.get("rentalDemandRatio")),
        "occupants": occupants,
        "money_left_in": _first_number(brr.get("money_left_in"), fe_brr.get("moneyLeftInDeal")),
    }


def normalise_saved_analysis(row: dict, user_id: str) -> dict | None:
    owned = _owned(row, user_id)
    if owned is None:
        return None
    form = _as_dict(owned.get("form_data"))
    results = _as_dict(owned.get("results"))
    backend = _as_dict(owned.get("backend_data"))
    strategy = normalise_strategy(
        _dig(form, "dealType", "deal_type", "strategy", "investmentType")
        or owned.get("investment_type")
        or results.get("deal_type")
    )
    engine = _extract_engine(owned, form, results, backend)
    listing = _as_dict(form.get("listing"))
    return {
        "id": str(owned.get("id")),
        "source": "saved_analyses",
        "strategy": strategy,
        "strategy_tags": [strategy] if strategy else [],
        "address": owned.get("address") or form.get("address"),
        "postcode": owned.get("postcode") or form.get("postcode"),
        "inputs": form,
        "engine": engine,
        "signals": _signals(strategy, form, results, listing, engine),
        "text_blob": _flatten_text(form, skip_keys={"_frontendMetrics", "frontendMetrics", "results", "backend_data"}),
    }


def normalise_screener_deal(row: dict, user_id: str) -> dict | None:
    owned = _owned(row, user_id)
    if owned is None:
        return None
    listing = _as_dict(owned.get("listing"))
    strategy = normalise_strategy(owned.get("strategy") or listing.get("strategyHint") or listing.get("dealType"))
    form = dict(listing)
    if owned.get("rent_pcm_gbp") is not None and "monthlyRent" not in form and "rentPcmGbp" not in form:
        form["rentPcmGbp"] = owned.get("rent_pcm_gbp")
    engine = {
        "sdlt": None,
        "yield": None,
        "net_yield": None,
        "cashflow_monthly": None,
        "cashflow_annual": None,
        "roi": None,
        "score": None,
    }
    return {
        "id": str(owned.get("id")),
        "source": "deals",
        "strategy": strategy,
        "strategy_tags": [strategy] if strategy else [],
        "address": listing.get("address"),
        "postcode": listing.get("postcode"),
        "inputs": form,
        "engine": engine,
        "signals": _signals(strategy, form, {}, listing, engine),
        "text_blob": _flatten_text(listing),
    }


def normalise_marketplace_deal(row: dict) -> dict | None:
    """A live marketplace card. Any signed-in user may open it; there is no owner check.

    The card never carries a full address or a listing photo.
    """
    if not row or row.get("status") not in (None, "live"):
        return None
    strategy = normalise_strategy(row.get("strategy"))
    gates = _as_dict(row.get("gates"))
    cashflow = parse_number(row.get("monthly_cashflow"))
    return {
        "id": str(row.get("id")),
        "source": "marketplace_deals",
        "strategy": strategy,
        "strategy_tags": [strategy] if strategy else [],
        "address": None,
        "postcode": row.get("postcode_district"),
        "inputs": {
            "purchasePrice": row.get("asking_price"),
            "strategy": row.get("strategy"),
            "postcode": row.get("postcode_district"),
            "areaLabel": row.get("area_label"),
        },
        "engine": {
            "sdlt": None,
            "yield": parse_number(row.get("gross_yield_pct")),
            "net_yield": None,
            "cashflow_monthly": cashflow,
            "cashflow_annual": None if cashflow is None else cashflow * 12,
            "roi": parse_number(row.get("cash_roi_pct")),
            "score": parse_number(row.get("score")),
        },
        "signals": _signals(strategy, {"purchasePrice": row.get("asking_price"), "arv": row.get("end_value")}, {}, {}, {
            "sdlt": None, "yield": None, "net_yield": None, "cashflow_monthly": cashflow,
            "cashflow_annual": None, "roi": None, "score": parse_number(row.get("score")),
        }),
        "text_blob": row.get("summary") or "",
        "checks": gates.get("checks") if isinstance(gates.get("checks"), dict) else {},
    }


def memory_context_for(user_id: str, deal: dict | None) -> dict:
    """Platform notes and this deal's snapshot, gate result and feedback.

    Empty when nothing has been stored. Failures stay empty so a chat still runs.
    """
    from memory.store import get_memory_store

    try:
        store = get_memory_store()
        district = None
        strategy = None
        if deal:
            postcode = str(deal.get("postcode") or "")
            district = postcode.split()[0] if postcode else None
            strategy = deal.get("strategy")
        platform = store.platform_context(district, strategy)
        deal_rows: list[dict] = []
        if deal and deal.get("id"):
            for kind in ("analysis_snapshot", "gate_result", "feedback"):
                deal_rows.extend(store.get("deal", str(deal["id"]), kind=kind))
        return {
            "platform": [{"kind": row.get("kind"), "summary": row.get("summary"), "key": row.get("key")} for row in platform[:8]],
            "deal": [{"kind": row.get("kind"), "summary": row.get("summary")} for row in deal_rows[:8]],
        }
    except Exception:
        return {"platform": [], "deal": []}


def load_user_deal(user_id: str, deal_id: str) -> dict | None:
    """Return the caller's saved analysis, their screener deal, or a live marketplace card.

    Saved analyses are preferred: they hold engine outputs. A screener handoff
    row is only used when the user has not analysed that id. A marketplace card
    is readable by any signed-in user.
    """
    from advisor.store import get_store

    store = get_store()
    saved = store.get_saved_analysis(user_id, deal_id)
    if saved is not None:
        return normalise_saved_analysis(saved, user_id)
    screener = store.get_screener_deal(user_id, deal_id)
    if screener is not None:
        return normalise_screener_deal(screener, user_id)
    getter = getattr(store, "get_marketplace_deal", None)
    if getter is not None:
        market = getter(deal_id)
        if market is not None:
            return normalise_marketplace_deal(market)
    try:
        from marketplace.store import get_marketplace_store
        market = get_marketplace_store().get_live(deal_id)
    except Exception:
        market = None
    if market is not None:
        return normalise_marketplace_deal(market)
    return None
