"""Deal score, ported from the frontend scorer.

Alignment: the financial-returns points that used to follow gross yield, and
the cash-on-cash points that filled up at 8% (BTL) or 12% (HMO), now follow
cash ROI on money in. Full points at 20% or more. Gross yield stays on the
breakdown as an information factor worth 0.
"""

from __future__ import annotations

from engine.money import round_half_away


def band_from_total(total: float) -> dict:
    if total >= 85:
        return {"label": "Exceptional", "colour": "teal"}
    if total >= 70:
        return {"label": "Good Deal", "colour": "green"}
    if total >= 55:
        return {"label": "Fair Deal", "colour": "amber"}
    if total >= 40:
        return {"label": "Marginal", "colour": "orange"}
    if total >= 25:
        return {"label": "Weak Deal", "colour": "red"}
    return {"label": "Poor Deal", "colour": "red"}


def marketplace_badge(label: str) -> str:
    if label in {"Exceptional", "Good Deal"}:
        return "Good"
    if label == "Fair Deal":
        return "Fair"
    return "Poor"


def _fmt_pct(number: float, dp: int = 1) -> str:
    return f"{number:.{dp}f}%"


def _fmt_gbp(number: float) -> str:
    rounded = int(round_half_away(number))
    if rounded >= 0:
        return f"£{rounded:,}"
    return f"-£{abs(rounded):,}"


def _tier(value: float, bands: list[tuple[float, float]], *, inverted: bool = False) -> float:
    for threshold, points in bands:
        if value <= threshold if inverted else value >= threshold:
            return points
    return 0


def cash_roi_points(roi: float, maximum: int) -> int:
    """Linear up to ``maximum``, full marks at 20% cash ROI on money in."""
    if roi <= 0:
        return 0
    capped = min(float(roi), 20.0)
    return int(round_half_away(maximum * capped / 20.0))


def _factor(score, maximum, name, value, note=None):
    row = {"name": name, "score": score, "maxScore": maximum, "value": value}
    if note:
        row["note"] = note
    return row


def _clamp(total, cap, reason, warnings):
    if total > cap:
        warnings.append(f"Score capped at {cap} — {reason}")
        return cap
    return total


def _hard_caps(total, data, warnings, flags):
    score = total
    hmo_exposure = data.get("strategy") == "hmo" or (data.get("strategy") == "brr" and data.get("brrrExitStrategy") == "hmo")
    if hmo_exposure and data.get("article4Status") == "active":
        score = _clamp(score, 70, "Article 4 active in this area", warnings)
        flags.append({
            "type": "article4_hmo",
            "message": "Article 4 direction in force",
            "impact": "An HMO conversion needs planning permission here. Permission is not guaranteed and adds cost, time and risk.",
        })
    if data.get("tenure") == "leasehold" and isinstance(data.get("leaseYearsRemaining"), (int, float)) and data["leaseYearsRemaining"] < 70:
        years = data["leaseYearsRemaining"]
        score = _clamp(score, 50, "Lease under 70 years remaining", warnings)
        flags.append({
            "type": "short_lease",
            "message": "Short lease — mortgage risk",
            "impact": f"Most lenders want 70 or more years left at application. This lease has {years} years left.",
        })
    if (
        data.get("strategy") == "r2sa"
        and isinstance(data.get("userOccupancyRate"), (int, float))
        and isinstance(data.get("airroiOccupancyAvg"), (int, float))
        and data["airroiOccupancyAvg"] > 0
        and data["userOccupancyRate"] > data["airroiOccupancyAvg"] * 1.2
    ):
        score = _clamp(score, 60, "Occupancy assumption more than 20% above the area average", warnings)
        flags.append({
            "type": "sa_occupancy_risk",
            "message": "Occupancy assumption above the area average",
            "impact": f"Assumed occupancy ({data['userOccupancyRate']:.0f}%) is well above the area average ({data['airroiOccupancyAvg']:.0f}%).",
        })
    cashflow = float(data.get("monthlyCashflow") or 0)
    if cashflow < -200:
        score = _clamp(score, 55, "Monthly cash flow below -£200", warnings)
        flags.append({
            "type": "negative_cashflow",
            "message": "Negative monthly cash flow",
            "impact": f"This deal costs {_fmt_gbp(abs(cashflow))} a month after expenses.",
        })
    elif cashflow < 0:
        flags.append({
            "type": "negative_cashflow",
            "message": "Negative monthly cash flow",
            "impact": f"This deal costs {_fmt_gbp(abs(cashflow))} a month after expenses.",
        })
    if data.get("strategy") == "development" and isinstance(data.get("profitOnGdv"), (int, float)) and data["profitOnGdv"] < 10:
        score = _clamp(score, 40, "Profit on end value below 10%", warnings)
        flags.append({
            "type": "dev_not_viable",
            "message": "Scheme not viable at these inputs",
            "impact": f"Profit on end value ({_fmt_pct(data['profitOnGdv'])}) is below 10%.",
        })
    if data.get("strategy") == "development" and isinstance(data.get("ltgdv"), (int, float)) and data["ltgdv"] > 70:
        flags.append({
            "type": "ltgdv_too_high",
            "message": "Loan to end value is above the usual lender maximum",
            "impact": f"Loan to end value is {_fmt_pct(data['ltgdv'])}. Development finance is difficult above about 70%.",
        })
    sold = data.get("avgSoldPriceArea")
    price = float(data.get("purchasePrice") or 0)
    if sold and sold > 0 and price > sold * 1.02:
        over = (price - sold) / sold * 100
        flags.append({
            "type": "above_market",
            "message": "Purchase price above comparable sales",
            "impact": f"Sold comparables average {_fmt_gbp(sold)}, {_fmt_pct(over)} below the purchase price of {_fmt_gbp(price)}.",
        })
    return score


def _finish(categories, data, warnings, flags, *, label_override=None):
    raw = sum(category["score"] for category in categories)
    total = _hard_caps(raw, data, warnings, flags)
    band = band_from_total(total)
    return {
        "total": total,
        "label": label_override(total, band["label"]) if label_override else band["label"],
        "colour": band["colour"],
        "categories": categories,
        "warnings": warnings,
        "criticalFlags": flags,
    }


def _gross_info(gross: float, name: str = "Gross yield"):
    return _factor(0, 0, name, _fmt_pct(gross), "Information only. The category scores cash ROI on money in.")


def score_btl(data: dict) -> dict:
    warnings, flags = [], []
    roi_pts = cash_roi_points(float(data.get("cashOnCashRoi") or 0), 23)
    cf_pts = _tier(float(data.get("monthlyCashflow") or 0), [(300, 12), (150, 9), (0, 5), (-100, 2)])
    cat1 = {
        "name": "Financial Returns",
        "score": roi_pts + cf_pts,
        "maxScore": 35,
        "factors": [
            _factor(roi_pts, 23, "Cash ROI on money in", _fmt_pct(float(data.get("cashOnCashRoi") or 0))),
            _factor(cf_pts, 12, "Monthly cash flow", _fmt_gbp(float(data.get("monthlyCashflow") or 0))),
            _gross_info(float(data.get("grossYield") or 0)),
        ],
    }
    pvm, pvm_value = 0, "No comparables data"
    if data.get("avgSoldPriceArea") and data["avgSoldPriceArea"] > 0:
        diff = (float(data["purchasePrice"]) - data["avgSoldPriceArea"]) / data["avgSoldPriceArea"]
        pvm = 12 if diff <= -0.2 else 9 if diff <= -0.1 else 6 if diff < 0 else 3 if diff <= 0.02 else 0
        pvm_value = f"{_fmt_pct(diff * 100)} vs area average {_fmt_gbp(data['avgSoldPriceArea'])}"
    rent_comps = data.get("rentalComparablesCount") or 0
    void_pct = data.get("areaVoidRate")
    if rent_comps >= 10 and (void_pct if void_pct is not None else 100) < 3:
        demand, demand_value = 8, f"{rent_comps} rental comps · void {_fmt_pct(void_pct or 0)}"
    elif rent_comps >= 5 or (void_pct is not None and void_pct < 5):
        demand = 5
        demand_value = f"{rent_comps} rental comps" + (f" · void {_fmt_pct(void_pct)}" if void_pct is not None else "")
    elif rent_comps >= 1:
        demand, demand_value = 2, f"{rent_comps} rental comps"
    else:
        demand, demand_value = 0, "No data"
    growth = _tier(float(data.get("areaPriceGrowth5yr") or 0), [(5, 5), (3, 3), (1, 1)])
    cat2 = {
        "name": "Market Position",
        "score": pvm + demand + growth,
        "maxScore": 25,
        "factors": [
            _factor(pvm, 12, "Purchase vs market", pvm_value),
            _factor(demand, 8, "Rental demand", demand_value),
            _factor(growth, 5, "Area price growth (5yr)", f"{_fmt_pct(data['areaPriceGrowth5yr'])} a year" if data.get("areaPriceGrowth5yr") is not None else "No data"),
        ],
    }
    ltv_pts = _tier(float(data.get("mortgageLtv") or 0), [(65, 8), (75, 5), (80, 2)], inverted=True)
    lease, lease_value = 7, "Freehold"
    if data.get("tenure") == "leasehold":
        years = float(data.get("leaseYearsRemaining") or 0)
        lease = 6 if years >= 125 else 4 if years >= 85 else 1 if years >= 70 else 0
        lease_value = f"Leasehold · {years:.0f} years remaining"
    cond_score = {"excellent": 5, "good": 4, "cosmetic": 2, "full-refurb": 1, "structural": 0, "unknown": 2}
    cond_label = {
        "excellent": "Excellent", "good": "Good", "cosmetic": "Needs cosmetic work",
        "full-refurb": "Needs a full refurb", "structural": "Structural works", "unknown": "Condition not specified",
    }
    condition = data.get("condition") or "unknown"
    yvb, yvb_value = 0, "No benchmark"
    if data.get("areaGrossYieldMedian") and data["areaGrossYieldMedian"] > 0:
        ratio = float(data.get("grossYield") or 0) / data["areaGrossYieldMedian"]
        yvb = 5 if ratio >= 1.5 else 4 if ratio >= 1.2 else 3 if ratio >= 1 else 1 if ratio >= 0.8 else 0
        yvb_value = f"{_fmt_pct(ratio * 100, 0)} of area median ({_fmt_pct(data['areaGrossYieldMedian'])})"
    cat3 = {
        "name": "Risk Factors",
        "score": ltv_pts + lease + cond_score.get(condition, 2) + yvb,
        "maxScore": 25,
        "factors": [
            _factor(ltv_pts, 8, "Mortgage LTV", _fmt_pct(float(data.get("mortgageLtv") or 0), 0)),
            _factor(lease, 7, "Tenure", lease_value),
            _factor(cond_score.get(condition, 2), 5, "Condition", cond_label.get(condition, condition)),
            _factor(yvb, 5, "Yield vs area benchmark", yvb_value),
        ],
    }
    price = float(data.get("purchasePrice") or 0)
    sdlt_ratio = (float(data.get("sdlt") or 0) / price * 100) if price else 0
    sdlt_pts = _tier(sdlt_ratio, [(3, 5), (5, 3), (8, 1)], inverted=True)
    capital_pts = _tier(float(data.get("totalCapitalRequired") or 0), [(30000, 5), (60000, 4), (100000, 2), (150000, 1)], inverted=True)
    national, national_value = 0, "No national benchmark"
    if data.get("nationalYieldMedian") and data.get("areaGrossYieldMedian"):
        if data["areaGrossYieldMedian"] > data["nationalYieldMedian"]:
            national = 5
        elif data["areaGrossYieldMedian"] >= data["nationalYieldMedian"] * 0.95:
            national = 3
        else:
            national = 1
        national_value = f"Area {_fmt_pct(data['areaGrossYieldMedian'])} vs national {_fmt_pct(data['nationalYieldMedian'])}"
    cat4 = {
        "name": "Deal Fundamentals",
        "score": sdlt_pts + capital_pts + national,
        "maxScore": 15,
        "factors": [
            _factor(sdlt_pts, 5, "Stamp duty share of price", _fmt_pct(sdlt_ratio)),
            _factor(capital_pts, 5, "Money in", _fmt_gbp(float(data.get("totalCapitalRequired") or 0))),
            _factor(national, 5, "Area vs national yield", national_value),
        ],
    }
    return _finish([cat1, cat2, cat3, cat4], data, warnings, flags)


def score_hmo(data: dict) -> dict:
    warnings, flags = [], []
    roi_pts = cash_roi_points(float(data.get("cashOnCashRoi") or 0), 20)
    cf_pts = _tier(float(data.get("monthlyCashflow") or 0), [(600, 10), (400, 8), (200, 5), (0, 2)])
    cat1 = {
        "name": "Financial Returns",
        "score": roi_pts + cf_pts,
        "maxScore": 30,
        "factors": [
            _factor(roi_pts, 20, "Cash ROI on money in", _fmt_pct(float(data.get("cashOnCashRoi") or 0))),
            _factor(cf_pts, 10, "Monthly cash flow", _fmt_gbp(float(data.get("monthlyCashflow") or 0))),
            _gross_info(float(data.get("grossYield") or 0), "Gross HMO yield"),
        ],
    }
    article = data.get("article4Status") or "unknown"
    a4_map = {"none": (15, "No Article 4 in this area"), "proposed": (5, "Article 4 proposed"), "active": (0, "Article 4 active"), "unknown": (2, "Article 4 status not confirmed")}
    a4, a4_value = a4_map.get(article, a4_map["unknown"])
    demand_map = {"high": (8, "High demand"), "moderate": (5, "Moderate demand"), "low": (1, "Low demand")}
    demand, demand_value = demand_map.get(data.get("hmoRoomDemand"), (2, "No demand data"))
    rent_pts, rent_value = 0, "No market average"
    if data.get("userRentPerRoom") and data.get("avgRoomRentMarket"):
        ratio = data["userRentPerRoom"] / data["avgRoomRentMarket"]
        rent_pts = 7 if ratio >= 1.1 else 5 if ratio >= 0.9 else 2 if ratio >= 0.8 else 0
        rent_value = f"{_fmt_gbp(data['userRentPerRoom'])} a room vs market {_fmt_gbp(data['avgRoomRentMarket'])}"
    cat2 = {
        "name": "HMO Market Factors",
        "score": a4 + demand + rent_pts,
        "maxScore": 30,
        "factors": [
            _factor(a4, 15, "Article 4 status", a4_value),
            _factor(demand, 8, "Room demand", demand_value),
            _factor(rent_pts, 7, "Room rent vs market", rent_value),
        ],
    }
    rooms = data.get("numberOfRooms") if data.get("numberOfRooms") is not None else data.get("bedrooms") or 0
    if rooms >= 5 and article != "active":
        licence, licence_value = 10, f"{rooms} rooms · mandatory licence · no Article 4"
    elif rooms >= 5:
        licence, licence_value = 2, f"{rooms} rooms · mandatory licence · Article 4 active"
    elif rooms == 4:
        licence, licence_value = 7, f"{rooms} rooms · additional licensing may apply"
    elif rooms == 3:
        licence, licence_value = 8, f"{rooms} rooms · may not need a licence"
    else:
        licence, licence_value = 0, f"{rooms} rooms"
    beds = data.get("bedrooms") or 0
    suit = 8 if beds >= 5 else 6 if beds == 4 else 3 if beds == 3 else 0
    ltv = float(data.get("mortgageLtv") or 0)
    ltv_pts = 7 if ltv <= 65 else 4 if ltv <= 75 else 0
    cat3 = {
        "name": "Risk Factors",
        "score": licence + suit + ltv_pts,
        "maxScore": 25,
        "factors": [
            _factor(licence, 10, "Licensing", licence_value),
            _factor(suit, 8, "Property suitability", f"{beds} bedrooms"),
            _factor(ltv_pts, 7, "Mortgage LTV", _fmt_pct(ltv, 0)),
        ],
    }
    pvm, pvm_value = 0, "No comparables"
    if data.get("avgSoldPriceArea") and data["avgSoldPriceArea"] > 0:
        diff = (float(data["purchasePrice"]) - data["avgSoldPriceArea"]) / data["avgSoldPriceArea"]
        pvm = 8 if diff <= -0.15 else 5 if diff <= -0.05 else 3 if diff <= 0.02 else 0
        pvm_value = f"{_fmt_pct(diff * 100)} vs area average"
    yvb, yvb_value = 0, "No benchmark"
    if data.get("areaGrossYieldMedian") and data["areaGrossYieldMedian"] > 0:
        ratio = float(data.get("grossYield") or 0) / data["areaGrossYieldMedian"]
        yvb = 7 if ratio >= 2 else 5 if ratio >= 1.5 else 3 if ratio >= 1 else 0
        yvb_value = f"{_fmt_pct(ratio * 100, 0)} of area median"
    cat4 = {
        "name": "Deal Fundamentals",
        "score": pvm + yvb,
        "maxScore": 15,
        "factors": [
            _factor(pvm, 8, "Purchase vs area average", pvm_value),
            _factor(yvb, 7, "Yield vs area benchmark", yvb_value),
        ],
    }
    return _finish([cat1, cat2, cat3, cat4], data, warnings, flags)


def score_brrrr(data: dict) -> dict:
    warnings, flags = [], []
    recovered = float(data.get("capitalRecoveredPct") or 0)
    cap = 20 if recovered >= 100 else 16 if recovered >= 85 else 11 if recovered >= 70 else 6 if recovered >= 50 else 2 if recovered >= 25 else 0
    left = float(data.get("cashLeftIn") or 0)
    left_pts = 10 if left <= 0 else 8 if left <= 15000 else 5 if left <= 30000 else 2 if left <= 50000 else 0
    cat1 = {
        "name": "Capital Recycling",
        "score": cap + left_pts,
        "maxScore": 30,
        "factors": [
            _factor(cap, 20, "Capital recovered", _fmt_pct(recovered, 0)),
            _factor(left_pts, 10, "Cash left in the deal", _fmt_gbp(left)),
        ],
    }
    uplift = float(data.get("arvUpliftMultiple") or 0)
    uplift_pts = 12 if uplift >= 3 else 9 if uplift >= 2 else 5 if uplift >= 1.5 else 2 if uplift >= 1 else 0
    arv_vs = float(data.get("arvVsPurchasePct") or 0)
    arv_pts = 8 if arv_vs >= 50 else 6 if arv_vs >= 30 else 4 if arv_vs >= 20 else 2 if arv_vs >= 10 else 0
    condition = data.get("condition")
    contingency = float(data.get("contingencyPct") or 0)
    if condition in {"full-refurb", "structural"}:
        realism = 5 if contingency >= 15 else 3 if contingency >= 10 else 0
        realism_value = f"{condition} works · contingency {_fmt_pct(contingency, 0)}"
    elif condition in {"cosmetic", "good", "excellent"}:
        realism, realism_value = 5, f"{condition} · budget aligns"
    else:
        realism, realism_value = 2, "Condition not specified"
    cat2 = {
        "name": "Refurb and value",
        "score": uplift_pts + arv_pts + realism,
        "maxScore": 25,
        "factors": [
            _factor(uplift_pts, 12, "Refurb uplift", f"{uplift:.2f}×"),
            _factor(arv_pts, 8, "End value vs purchase", _fmt_pct(arv_vs)),
            _factor(realism, 5, "Refurb budget", realism_value),
        ],
    }
    exit_name = data.get("brrrExitStrategy") or "btl"
    post_cf = float(data.get("postRefiCashflow") if data.get("postRefiCashflow") is not None else data.get("monthlyCashflow") or 0)
    post_pts = _tier(post_cf, [(400, 12), (200, 9), (100, 5), (0, 2)])
    if exit_name == "sa":
        yield_pts = _tier(post_cf, [(800, 8), (500, 6), (250, 3), (0, 1)])
        yield_factor = _factor(yield_pts, 8, "Short-stay monthly profit", _fmt_gbp(post_cf))
    else:
        yield_pts = cash_roi_points(float(data.get("cashOnCashRoi") or 0), 8)
        yield_name = "Cash ROI on money left in"
        shown = float(data.get("yieldOnArv") or 0)
        yield_factor = _factor(yield_pts, 8, yield_name, _fmt_pct(float(data.get("cashOnCashRoi") or 0)))
        info = _gross_info(shown, "Yield on end value" if exit_name != "hmo" else "Yield on end value (HMO)")
    roce = float(data.get("roce") or 0)
    roce_pts = 5 if roce >= 200 or left <= 0 else 3 if roce >= 100 else 1 if roce >= 50 else 0
    factors = [
        _factor(post_pts, 12, "Post-refinance cash flow", _fmt_gbp(post_cf)),
        yield_factor,
        _factor(roce_pts, 5, "Capital recycled", _fmt_pct(roce, 0)),
    ]
    if exit_name != "sa":
        factors.append(info)
    cat3 = {"name": "Post-refinance position", "score": post_pts + yield_pts + roce_pts, "maxScore": 25, "factors": factors}
    bridge = float(data.get("bridgingTermMonths") or 0)
    bridge_pts = 8 if bridge <= 4 else 6 if bridge <= 6 else 3 if bridge <= 9 else 0
    refi = float(data.get("refinanceLtv") if data.get("refinanceLtv") is not None else 75)
    refi_pts = 7 if refi <= 65 else 4 if refi <= 72 else 2 if refi <= 75 else 0
    hmo_exit = exit_name == "hmo" or (exit_name == "btl" and data.get("brrrExitStrategy") is None and (data.get("numberOfRooms") or data.get("bedrooms") or 0) >= 4)
    if hmo_exit:
        if data.get("article4Status") == "active":
            a4, a4_value = 0, "Article 4 active and the exit is an HMO"
        elif data.get("article4Status") == "none":
            a4, a4_value = 5, "No Article 4"
        else:
            a4, a4_value = 2, "Article 4 status unconfirmed"
    else:
        a4, a4_value = 5, "Exit is not an HMO"
    cat4 = {
        "name": "Risk Factors",
        "score": bridge_pts + refi_pts + a4,
        "maxScore": 20,
        "factors": [
            _factor(bridge_pts, 8, "Bridging term", f"{bridge:.0f} months"),
            _factor(refi_pts, 7, "Refinance LTV", _fmt_pct(refi, 0)),
            _factor(a4, 5, "Article 4 on an HMO exit", a4_value),
        ],
    }
    categories = [cat1, cat2, cat3, cat4]
    if exit_name == "sa" and isinstance(data.get("userOccupancyRate"), (int, float)) and data["userOccupancyRate"] > 80:
        warnings.append(f"Short-stay occupancy of {data['userOccupancyRate']:.0f}% is optimistic. Score reduced by 10.")
        flags.append({
            "type": "sa_occupancy_risk",
            "message": "Optimistic short-stay occupancy",
            "impact": f"Assumed occupancy ({data['userOccupancyRate']:.0f}%) is above a sustainable range of about 65–75%.",
        })
        raw = max(0, sum(c["score"] for c in categories) - 10)
        total = _hard_caps(raw, data, warnings, flags)
        band = band_from_total(total)
        exit_label = "SA"
        label = f"Strong BRRRR → {exit_label}" if total >= 70 else f"{band['label']} (BRRRR → {exit_label})"
        return {"total": total, "label": label, "colour": band["colour"], "categories": categories, "warnings": warnings, "criticalFlags": flags}
    exit_label = "SA" if exit_name == "sa" else "HMO" if exit_name == "hmo" else "BTL"

    def _label(total, base):
        return f"Strong BRRRR → {exit_label}" if total >= 70 else f"{base} (BRRRR → {exit_label})"

    return _finish(categories, data, warnings, flags, label_override=_label)


def score_flip(data: dict) -> dict:
    warnings, flags = [], []
    profit = float(data.get("netProfit") or 0)
    profit_pts = 15 if profit >= 50000 else 12 if profit >= 30000 else 8 if profit >= 20000 else 4 if profit >= 10000 else 1 if profit >= 5000 else 0
    roi = float(data.get("netRoi") or 0)
    roi_pts = _tier(roi, [(20, 12), (15, 9), (10, 5), (5, 2)])
    margin = float(data.get("profitMarginPct") or 0)
    margin_pts = _tier(margin, [(15, 8), (10, 6), (7, 3), (4, 1)])
    cat1 = {
        "name": "Profit Metrics",
        "score": profit_pts + roi_pts + margin_pts,
        "maxScore": 35,
        "factors": [
            _factor(profit_pts, 15, "Net profit after tax", _fmt_gbp(profit)),
            _factor(roi_pts, 12, "Net ROI on money in", _fmt_pct(roi)),
            _factor(margin_pts, 8, "Profit margin vs end value", _fmt_pct(margin)),
        ],
    }
    rule = data.get("rule70Passes")
    rule_pts, rule_value = (10, "Passes the 70% rule") if rule is True else (0, "Fails the 70% rule") if rule is False else (0, "Not assessed")
    pvm, pvm_value = 0, "No comparables"
    if data.get("avgSoldPriceArea") and data["avgSoldPriceArea"] > 0:
        diff = (float(data["purchasePrice"]) - data["avgSoldPriceArea"]) / data["avgSoldPriceArea"]
        pvm = 8 if diff <= -0.2 else 5 if diff <= -0.1 else 2 if diff < 0 else 0
        pvm_value = f"{_fmt_pct(diff * 100)} vs area average"
    comps = data.get("arvCompsCount") or 0
    comp_pts = 7 if comps >= 5 else 5 if comps >= 3 else 2 if comps >= 1 else 0
    cat2 = {
        "name": "Deal Structure",
        "score": rule_pts + pvm + comp_pts,
        "maxScore": 25,
        "factors": [
            _factor(rule_pts, 10, "70% rule", rule_value),
            _factor(pvm, 8, "Purchase vs market", pvm_value),
            _factor(comp_pts, 7, "End-value evidence", f"{comps} comparables"),
        ],
    }
    months = float(data.get("flipMonths") or 0)
    time_pts = 8 if months <= 4 else 6 if months <= 6 else 3 if months <= 9 else 0
    contingency = float(data.get("contingencyPct") or 0)
    cont_pts = 8 if contingency >= 20 else 6 if contingency >= 15 else 3 if contingency >= 10 else 0
    cost_vs = float(data.get("totalCostVsArvPct") or 0)
    exit_pts = 9 if 0 < cost_vs <= 80 else 4 if cost_vs <= 90 and cost_vs > 0 else 0
    exit_value = f"Total cost {_fmt_pct(cost_vs)} of end value" if cost_vs else "Not calculated"
    cat3 = {
        "name": "Risk Factors",
        "score": time_pts + cont_pts + exit_pts,
        "maxScore": 25,
        "factors": [
            _factor(time_pts, 8, "Timeline", f"{months:.0f} months"),
            _factor(cont_pts, 8, "Contingency", _fmt_pct(contingency, 0)),
            _factor(exit_pts, 9, "Exit margin", exit_value),
        ],
    }
    growth = float(data.get("flipAreaPriceGrowth") if data.get("flipAreaPriceGrowth") is not None else data.get("areaPriceGrowth5yr") or 0)
    growth_pts = _tier(growth, [(5, 8), (3, 5), (1, 2)])
    sold = data.get("flipSoldComps") if data.get("flipSoldComps") is not None else data.get("soldComparablesCount") or 0
    sold_pts = 7 if sold >= 10 else 4 if sold >= 5 else 1 if sold >= 1 else 0
    cat4 = {
        "name": "Market Conditions",
        "score": growth_pts + sold_pts,
        "maxScore": 15,
        "factors": [
            _factor(growth_pts, 8, "Area price trend", f"{_fmt_pct(growth)} a year"),
            _factor(sold_pts, 7, "Recent sales", f"{sold} sales"),
        ],
    }
    return _finish([cat1, cat2, cat3, cat4], data, warnings, flags)


def score_sa(data: dict) -> dict:
    warnings, flags = [], []
    profit = float(data.get("monthlyNetProfit") if data.get("monthlyNetProfit") is not None else data.get("monthlyCashflow") or 0)
    profit_pts = 15 if profit >= 800 else 12 if profit >= 500 else 8 if profit >= 300 else 4 if profit >= 100 else 1 if profit >= 0 else 0
    ratio = float(data.get("revenueToCostsRatio") or 0)
    ratio_pts = 10 if ratio >= 2 else 7 if ratio >= 1.5 else 4 if ratio >= 1.2 else 1 if ratio >= 1 else 0
    roi_pts = cash_roi_points(float(data.get("cashOnCashRoi") or 0), 5)
    cat1 = {
        "name": "Financial Returns",
        "score": profit_pts + ratio_pts + roi_pts,
        "maxScore": 30,
        "factors": [
            _factor(profit_pts, 15, "Monthly net profit", _fmt_gbp(profit)),
            _factor(ratio_pts, 10, "Revenue to costs", f"{ratio:.2f}×"),
            _factor(roi_pts, 5, "Cash ROI on money in", _fmt_pct(float(data.get("cashOnCashRoi") or 0))),
            _gross_info(float(data.get("grossYield") or 0), "Gross yield (if owned)"),
        ],
    }
    occ = float(data.get("airroiOccupancyAvg") or 0)
    if occ >= 75:
        occ_pts, occ_value = 15, f"Area average {_fmt_pct(occ, 0)}"
    elif occ >= 65:
        occ_pts, occ_value = 11, f"Area average {_fmt_pct(occ, 0)}"
    elif occ >= 55:
        occ_pts, occ_value = 6, f"Area average {_fmt_pct(occ, 0)}"
    elif occ >= 45:
        occ_pts, occ_value = 2, f"Area average {_fmt_pct(occ, 0)}"
    else:
        occ_pts, occ_value = 0, "No area occupancy data"
    rate_pts, rate_value = 0, "No market rate"
    if data.get("userNightlyRate") and data.get("airroiNightlyRate"):
        rate_ratio = data["userNightlyRate"] / data["airroiNightlyRate"]
        rate_pts = 10 if rate_ratio <= 1 else 7 if rate_ratio <= 1.15 else 3 if rate_ratio <= 1.3 else 0
        rate_value = f"Your rate {_fmt_gbp(data['userNightlyRate'])} vs market {_fmt_gbp(data['airroiNightlyRate'])}"
    listings = data.get("activeListingsArea") or 0
    list_pts = 5 if 0 < listings < 100 else 3 if listings < 300 else 1 if listings < 700 else 0
    list_value = f"{listings} active listings" if listings else "No data"
    cat2 = {
        "name": "Market Demand",
        "score": occ_pts + rate_pts + list_pts,
        "maxScore": 30,
        "factors": [
            _factor(occ_pts, 15, "Area occupancy", occ_value),
            _factor(rate_pts, 10, "Nightly rate vs market", rate_value),
            _factor(list_pts, 5, "Active listings", list_value),
        ],
    }
    occ_risk, occ_risk_value = 0, "No comparison"
    if isinstance(data.get("userOccupancyRate"), (int, float)) and isinstance(data.get("airroiOccupancyAvg"), (int, float)) and data["airroiOccupancyAvg"] > 0:
        diff = data["userOccupancyRate"] - data["airroiOccupancyAvg"]
        occ_risk = 10 if diff <= 0 else 6 if diff <= 10 else 2 if diff <= 20 else 0
        occ_risk_value = f"Yours {_fmt_pct(data['userOccupancyRate'], 0)} vs market {_fmt_pct(data['airroiOccupancyAvg'], 0)}"
    sa_article = data.get("saArticle4Risk") or "none"
    sa_pts, sa_value = {"none": (8, "No short-let restriction known"), "some": (3, "Some short-let restrictions"), "active": (0, "Short-let restriction in force")}.get(sa_article, (8, "No short-let restriction known"))
    be = float(data.get("breakEvenOccupancy") or 0)
    be_pts = 7 if 0 < be < 40 else 5 if be < 55 else 2 if be < 65 else 0
    be_value = f"{_fmt_pct(be, 0)} break-even" if be else "Not calculated"
    cat3 = {
        "name": "Risk Factors",
        "score": occ_risk + sa_pts + be_pts,
        "maxScore": 25,
        "factors": [
            _factor(occ_risk, 10, "Occupancy assumption", occ_risk_value),
            _factor(sa_pts, 8, "Short-let rules", sa_value),
            _factor(be_pts, 7, "Break-even occupancy", be_value),
        ],
    }
    ownership = data.get("ownershipType")
    if ownership == "own":
        own_pts, own_value = 5, "Owned"
    elif ownership == "rent-to-sa":
        own_pts, own_value = 3, "Leased, with consent"
    elif ownership == "rent-to-sa-no-consent":
        own_pts, own_value = 0, "Leased — consent not confirmed"
        flags.append({
            "type": "rent_to_sa_no_consent",
            "message": "Owner consent not confirmed",
            "impact": "Running short stays without written consent breaches most tenancies. Get permission in writing first.",
        })
    else:
        own_pts, own_value = 0, "Ownership not specified"
    fee = float(data.get("platformFeePct") or 0)
    fee_pts = 5 if fee < 15 else 3 if fee <= 20 else 1
    payback = float(data.get("capitalPaybackMonths") or 0)
    pay_pts = 5 if 0 < payback < 12 else 3 if payback < 24 else 1 if payback < 36 else 0
    pay_value = f"{payback:.1f} months" if payback else "Not calculated"
    cat4 = {
        "name": "Setup and structure",
        "score": own_pts + fee_pts + pay_pts,
        "maxScore": 15,
        "factors": [
            _factor(own_pts, 5, "Ownership", own_value),
            _factor(fee_pts, 5, "Platform fee", _fmt_pct(fee, 0)),
            _factor(pay_pts, 5, "Capital payback", pay_value),
        ],
    }
    return _finish([cat1, cat2, cat3, cat4], data, warnings, flags)


def score_development(data: dict) -> dict:
    warnings, flags = [], []
    pog = float(data.get("profitOnGdv") or 0)
    pog_pts = 15 if pog >= 25 else 12 if pog >= 20 else 7 if pog >= 15 else 3 if pog >= 10 else 0
    poc = float(data.get("profitOnCost") or 0)
    poc_pts = 12 if poc >= 30 else 9 if poc >= 25 else 5 if poc >= 18 else 0
    irr = float(data.get("irr") or 0)
    irr_pts = 8 if irr >= 25 else 6 if irr >= 18 else 3 if irr >= 12 else 0
    cat1 = {
        "name": "Viability",
        "score": pog_pts + poc_pts + irr_pts,
        "maxScore": 35,
        "factors": [
            _factor(pog_pts, 15, "Profit on end value", _fmt_pct(pog)),
            _factor(poc_pts, 12, "Profit on cost", _fmt_pct(poc)),
            _factor(irr_pts, 8, "IRR", _fmt_pct(irr)),
        ],
    }
    land = float(data.get("landVsRlvPct") or 0)
    if land <= 0:
        land_pts, land_value = 0, "Residual land value not calculated"
    elif land <= 80:
        land_pts, land_value = 12, f"Land at {_fmt_pct(land, 0)} of residual value"
    elif land <= 95:
        land_pts, land_value = 8, f"Land at {_fmt_pct(land, 0)} of residual value"
    elif land <= 105:
        land_pts, land_value = 4, f"Land at {_fmt_pct(land, 0)} of residual value"
    else:
        land_pts, land_value = 0, f"Land at {_fmt_pct(land, 0)} of residual value"
    comps = data.get("gdvCompsCount") or 0
    comp_pts = 8 if comps >= 5 else 5 if comps >= 3 else 2 if comps >= 1 else 0
    absorption = data.get("absorptionMarket")
    abs_pts, abs_value = {"active": (5, "Active market"), "moderate": (3, "Moderate market"), "slow": (0, "Slow market")}.get(absorption, (0, "Market activity unknown"))
    cat2 = {
        "name": "Land and market",
        "score": land_pts + comp_pts + abs_pts,
        "maxScore": 25,
        "factors": [
            _factor(land_pts, 12, "Land price vs residual value", land_value),
            _factor(comp_pts, 8, "End-value evidence", f"{comps} comparables"),
            _factor(abs_pts, 5, "Absorption", abs_value),
        ],
    }
    ltgdv = float(data.get("ltgdv") or 0)
    ltgdv_pts = 12 if ltgdv <= 55 else 9 if ltgdv <= 60 else 5 if ltgdv <= 65 else 1 if ltgdv <= 70 else 0
    ltc = float(data.get("ltc") or 0)
    ltc_pts = 8 if ltc <= 60 else 6 if ltc <= 65 else 3 if ltc <= 70 else 0
    roe = float(data.get("roe") or 0)
    roe_pts = 5 if roe >= 40 else 3 if roe >= 25 else 1 if roe >= 15 else 0
    cat3 = {
        "name": "Lender metrics",
        "score": ltgdv_pts + ltc_pts + roe_pts,
        "maxScore": 25,
        "factors": [
            _factor(ltgdv_pts, 12, "Loan to end value", _fmt_pct(ltgdv)),
            _factor(ltc_pts, 8, "Loan to cost", _fmt_pct(ltc)),
            _factor(roe_pts, 5, "Return on equity", _fmt_pct(roe)),
        ],
    }
    planning = data.get("planningStatus")
    plan_map = {
        "full-planning": (8, "Full permission granted"),
        "outline": (6, "Outline permission"),
        "pre-application": (3, "Pre-application"),
        "permitted-development": (6, "Permitted development"),
        "lapsed": (1, "Permission lapsed"),
    }
    if planning == "no-planning":
        plan_pts = 0 if data.get("devSiteType") == "greenfield" else 2
        plan_value = f"No planning · {data.get('devSiteType') or 'site type unknown'}"
    else:
        plan_pts, plan_value = plan_map.get(planning, (0, "Planning status unknown"))
    construction = {
        "conversion": (7, "Conversion"),
        "new-build-traditional": (5, "Traditional new build"),
        "new-build-timber-frame": (4, "Timber frame"),
        "new-build-modular": (4, "Modular"),
        "demolition-and-build": (2, "Demolish and rebuild"),
        "refurbishment": (7, "Refurbishment"),
        "extension": (6, "Extension"),
    }
    cons_pts, cons_value = construction.get(data.get("constructionType"), (0, "Construction type not specified"))
    cat4 = {
        "name": "Risk Factors",
        "score": plan_pts + cons_pts,
        "maxScore": 15,
        "factors": [
            _factor(plan_pts, 8, "Planning", plan_value),
            _factor(cons_pts, 7, "Construction", cons_value),
        ],
    }
    return _finish([cat1, cat2, cat3, cat4], data, warnings, flags)


_SCORERS = {
    "btl": score_btl,
    "hmo": score_hmo,
    "brr": score_brrrr,
    "flip": score_flip,
    "r2sa": score_sa,
    "development": score_development,
}


def score_deal(data: dict) -> dict:
    scorer = _SCORERS.get(data.get("strategy") or "btl")
    if scorer is None:
        return {
            "total": 0,
            "label": "Poor Deal",
            "colour": "red",
            "categories": [],
            "warnings": [f"No scorer for strategy {data.get('strategy')!r}."],
            "criticalFlags": [],
        }
    return scorer(data)
