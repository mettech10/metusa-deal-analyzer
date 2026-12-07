"""Map a parsed deal and its results into the scorer input."""

from __future__ import annotations

import re


def _strategy(kind: str | None) -> str:
    return kind if kind in {"btl", "hmo", "brr", "flip", "r2sa", "development"} else "btl"


def _tenure(value: str | None) -> str:
    return value if value in {"freehold", "leasehold"} else "unknown"


def _condition(value: str | None) -> str:
    return value if value in {"excellent", "good", "cosmetic", "full-refurb", "structural"} else "unknown"


def _article4(backend: dict | None) -> str:
    block = (backend or {}).get("article_4") or (backend or {}).get("article4") or {}
    if not isinstance(block, dict) or not block:
        return "unknown"
    if block.get("is_article_4") is True or block.get("active") is True:
        return "active"
    if block.get("is_article_4") is False and block.get("known") is True:
        return "none"
    if block.get("status") in {"active", "proposed", "none", "unknown"}:
        return block["status"]
    return "unknown"


def _hmo_demand(backend: dict | None) -> str:
    rent = len((backend or {}).get("rent_comparables") or [])
    sold = len((backend or {}).get("sold_comparables") or [])
    if rent >= 10 and sold >= 10:
        return "high"
    if rent >= 5 or sold >= 5:
        return "moderate"
    if rent >= 1 or sold >= 1:
        return "low"
    return "unknown"


def _sa_article(postcode: str | None) -> str:
    pc = (postcode or "").upper().strip()
    if not pc:
        return "none"
    if pc.startswith("EH"):
        return "active"
    for prefix in ("EC", "NW", "SE", "SW", "WC", "E", "N", "W"):
        if re.match(rf"^{prefix}\d", pc):
            return "some"
    return "none"


def build_scoring_input(data: dict, results: dict, backend: dict | None) -> dict:
    strategy = _strategy(data.get("investmentType"))
    backend = backend or {}
    if data.get("purchaseType") == "cash":
        ltv = 0
    else:
        ltv = max(0, 100 - float(data.get("depositPercentage") or 0))
    sold_avg = backend.get("avg_sold_price")
    if sold_avg is None:
        house = backend.get("house_valuation") or {}
        sold_avg = house.get("estimate") if isinstance(house, dict) else None
    benchmark = backend.get("postcode_benchmark") or {}
    regional = backend.get("regional_benchmark") or {}
    if not isinstance(benchmark, dict):
        benchmark = {}
    if not isinstance(regional, dict):
        regional = {}

    payload: dict = {
        "strategy": strategy,
        "grossYield": results.get("grossYield") or 0,
        "netYield": results.get("netYield") or 0,
        "monthlyCashflow": results.get("monthlyCashFlow") or 0,
        "cashOnCashRoi": results.get("cashOnCashReturn") or 0,
        "totalCapitalRequired": results.get("totalCapitalRequired") or 0,
        "purchasePrice": data.get("purchasePrice") or 0,
        "sdlt": results.get("sdltAmount") or 0,
        "mortgageLtv": ltv,
        "tenure": _tenure(data.get("tenureType")),
        "leaseYearsRemaining": data.get("leaseYears"),
        "bedrooms": data.get("bedrooms") or 0,
        "condition": _condition(data.get("condition")),
        "numberOfRooms": data.get("roomCount"),
        "avgSoldPriceArea": sold_avg,
        "soldComparablesCount": len(backend.get("sold_comparables") or []) if isinstance(backend.get("sold_comparables"), list) else backend.get("soldComparablesCount"),
        "rentalComparablesCount": len(backend.get("rent_comparables") or []) if isinstance(backend.get("rent_comparables"), list) else None,
        "areaVoidRate": benchmark.get("void_rate_pct"),
        "areaPriceGrowth5yr": benchmark.get("price_growth_5yr_pct"),
        "areaGrossYieldMedian": benchmark.get("gross_yield_median") if benchmark.get("gross_yield_median") is not None else regional.get("regional_median_yield"),
        "nationalYieldMedian": backend.get("nationalYieldMedian"),
        "houseValuationEstimate": (backend.get("house_valuation") or {}).get("estimate") if isinstance(backend.get("house_valuation"), dict) else None,
        "article4Status": _article4(backend),
    }
    if strategy == "hmo":
        payload["hmoRoomDemand"] = _hmo_demand(backend)
        payload["userRentPerRoom"] = data.get("avgRoomRate")
        payload["avgRoomRentMarket"] = backend.get("avgRoomRentMarket")
    if strategy == "brr":
        payload["brrrExitStrategy"] = data.get("brrrExitStrategy") or "btl"
        payload["capitalRecoveredPct"] = results.get("brrrrCapitalRecycledPct")
        payload["cashLeftIn"] = results.get("moneyLeftInDeal")
        payload["arvUpliftMultiple"] = results.get("brrrrRefurbUpliftRatio")
        if data.get("arv") and data.get("purchasePrice"):
            payload["arvVsPurchasePct"] = (float(data["arv"]) - float(data["purchasePrice"])) / float(data["purchasePrice"]) * 100
        payload["bridgingTermMonths"] = data.get("bridgingTermMonths")
        payload["refinanceLtv"] = data.get("refinanceLTV")
        payload["postRefiCashflow"] = results.get("monthlyCashFlow")
        if data.get("arv"):
            payload["yieldOnArv"] = (float(results.get("monthlyIncome") or 0) * 12 / float(data["arv"])) * 100
        invested = results.get("brrrrTotalCashInvested")
        returned = results.get("brrrrCapitalReturned")
        if invested:
            payload["roce"] = (float(returned or 0) / float(invested)) * 100
        payload["contingencyPct"] = data.get("refurbContingencyPercent")
        payload["userOccupancyRate"] = data.get("saOccupancyRate")
    if strategy == "flip":
        payload["netProfit"] = results.get("flipPostTaxProfit") if results.get("flipPostTaxProfit") is not None else results.get("flipNetProfit")
        payload["netRoi"] = results.get("flipPostTaxROI") if results.get("flipPostTaxROI") is not None else results.get("flipROI")
        if data.get("arv") and results.get("flipPreTaxProfit") is not None:
            payload["profitMarginPct"] = float(results["flipPreTaxProfit"]) / float(data["arv"]) * 100
            payload["totalCostVsArvPct"] = (float(data["arv"]) - float(results["flipPreTaxProfit"])) / float(data["arv"]) * 100
        rule = results.get("flipPassesStrict70")
        if rule is None:
            rule = results.get("flipPassesSimple70")
        payload["rule70Passes"] = rule
        payload["arvCompsCount"] = len(backend.get("sold_comparables") or []) if data.get("arvBasis") == "comparables" and isinstance(backend.get("sold_comparables"), list) else 0
        payload["contingencyPct"] = data.get("refurbContingencyPercent")
        payload["flipMonths"] = results.get("flipTotalProjectMonths")
        payload["flipAreaPriceGrowth"] = benchmark.get("price_growth_5yr_pct")
        payload["flipSoldComps"] = len(backend.get("sold_comparables") or []) if isinstance(backend.get("sold_comparables"), list) else None
    if strategy == "r2sa":
        expenses = float(results.get("monthlyExpenses") or 0)
        mortgage = float(results.get("monthlyMortgagePayment") or 0)
        income = float(results.get("monthlyIncome") or 0)
        total_costs = expenses + mortgage
        if total_costs > 0:
            payload["revenueToCostsRatio"] = income / total_costs
        if data.get("saNightlyRate"):
            revenue_at_100 = float(data["saNightlyRate"]) * 30
            if revenue_at_100:
                payload["breakEvenOccupancy"] = total_costs / revenue_at_100 * 100
        if float(results.get("monthlyCashFlow") or 0) > 0 and results.get("totalCapitalRequired"):
            payload["capitalPaybackMonths"] = float(results["totalCapitalRequired"]) / float(results["monthlyCashFlow"])
        if data.get("saOwnershipType") == "own":
            payload["ownershipType"] = "own"
        elif data.get("saOwnershipType") == "rent-to-sa":
            payload["ownershipType"] = "rent-to-sa"
        payload["monthlyNetProfit"] = results.get("monthlyCashFlow")
        payload["userOccupancyRate"] = data.get("saOccupancyRate")
        payload["userNightlyRate"] = data.get("saNightlyRate")
        payload["platformFeePct"] = data.get("saPlatformFeePercent")
        payload["airroiOccupancyAvg"] = backend.get("airroiOccupancyAvg")
        payload["airroiNightlyRate"] = backend.get("airroiNightlyRate")
        payload["activeListingsArea"] = backend.get("activeListingsArea")
        payload["saArticle4Risk"] = _sa_article(data.get("postcode"))
    if strategy == "development":
        dev = results.get("development") or {}
        payload["profitOnGdv"] = dev.get("profitOnGDV")
        payload["profitOnCost"] = dev.get("profitOnCost")
        payload["ltgdv"] = dev.get("ltgdv")
        payload["ltc"] = dev.get("ltc")
        payload["roe"] = dev.get("roe")
        payload["irr"] = dev.get("irr")
        if dev.get("residualLandValue") and dev.get("acquisitionPrice"):
            payload["landVsRlvPct"] = float(dev["acquisitionPrice"]) / float(dev["residualLandValue"]) * 100
        sold_n = len(backend.get("sold_comparables") or []) if isinstance(backend.get("sold_comparables"), list) else 0
        payload["gdvCompsCount"] = sold_n
        payload["absorptionMarket"] = "active" if sold_n >= 10 else "moderate" if sold_n >= 5 else "slow" if sold_n >= 1 else "unknown"
        payload["planningStatus"] = data.get("devPlanningStatus")
        payload["constructionType"] = data.get("devConstructionType")
        payload["devSiteType"] = data.get("devSiteType")
    return payload
