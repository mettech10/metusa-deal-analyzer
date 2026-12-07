"""Sold-comparable valuation.

Selection weights follow the frontend comps engine. The methodology adds a
400 m start radius, optional widening, an EPC floor-area join, and a
price-per-square-metre value when enough comps have a floor area.
"""

from __future__ import annotations

import math
from datetime import date, datetime

from engine.checks import bmv_check, price_to_comps_band
from engine.money import r0, r2
from methodology import METHODOLOGY_VERSION, load_params

_FULL_POSTCODE = __import__("re").compile(r"^[A-Z]{1,2}\d[A-Z\d]? \d[A-Z]{2}$")


def type_family(label: str | None) -> str:
    text = (label or "").lower()
    if "detached" in text and "semi" not in text:
        return "detached"
    if "semi" in text:
        return "semi"
    if "terrac" in text:
        return "terraced"
    if any(token in text for token in ("flat", "apartment", "maisonette")):
        return "flat"
    if "bungalow" in text:
        return "bungalow"
    return "other"


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 0:
        return (ordered[mid - 1] + ordered[mid]) / 2
    return ordered[mid]


def weighted_median(pairs: list[dict]) -> float | None:
    valid = [pair for pair in pairs if pair.get("weight", 0) > 0 and math.isfinite(pair.get("value", 0))]
    if not valid:
        return None
    ordered = sorted(valid, key=lambda pair: pair["value"])
    total = sum(pair["weight"] for pair in ordered)
    acc = 0.0
    for pair in ordered:
        acc += pair["weight"]
        if acc >= total / 2:
            return pair["value"]
    return ordered[-1]["value"]


def _months_between(sold: str, today: date) -> float:
    try:
        day = datetime.strptime(sold[:10], "%Y-%m-%d").date()
    except ValueError:
        return 999
    return max(0.0, (today - day).days / 30.44)


def similarity_weight(comp: dict, subject: dict, *, radius_m: float, months: float) -> float:
    distance = max(0.0, 1 - float(comp.get("distanceM") or 0) / max(1, radius_m))
    recency = max(0.0, 1 - float(comp.get("monthsAgo") or 0) / max(1, months))
    likeness = 1.0
    if subject.get("bedrooms") is not None and comp.get("bedrooms") is not None:
        delta = abs(int(subject["bedrooms"]) - int(comp["bedrooms"]))
        likeness *= 1 if delta == 0 else 0.7 if delta == 1 else 0.4
    else:
        likeness *= 0.85
    if subject.get("propertyType") and comp.get("propertyType"):
        likeness *= 1 if type_family(subject["propertyType"]) == type_family(comp["propertyType"]) else 0.6
    return max(0.01, distance * 0.4 + recency * 0.25 + likeness * 0.35)


def similarity_band(weight: float) -> int:
    return max(1, min(5, int(round(1 + weight * 4))))


def _floor_sqm(comp: dict) -> float | None:
    if comp.get("floorAreaSqm"):
        return float(comp["floorAreaSqm"])
    if comp.get("floorAreaSqft"):
        return float(comp["floorAreaSqft"]) / 10.7639
    return None


def value_from_comps(subject: dict, comps: list[dict], *, today: date | None = None, radius_m: float | None = None) -> dict:
    """Pure valuation. ``comps`` are already inside the chosen radius."""
    params = load_params()["comps"]
    today = today or date.today()
    radius = radius_m or params["startRadiusM"]
    months = params["soldWithinMonths"]
    adjustments: list[str] = []
    excluded: list[str] = []
    usable = []
    for comp in comps:
        if not comp.get("soldPrice") or float(comp["soldPrice"]) <= 0:
            excluded.append(f"{comp.get('address') or 'Unknown'}: no sold price")
            continue
        age = _months_between(str(comp.get("soldDate") or ""), today)
        if age > months:
            excluded.append(f"{comp.get('address') or 'Unknown'}: sold more than {months} months ago")
            continue
        row = dict(comp)
        row["monthsAgo"] = age
        row["floorSqm"] = _floor_sqm(row)
        usable.append(row)
    empty = {
        "methodologyVersion": METHODOLOGY_VERSION,
        "endValue": None,
        "method": "weighted_median",
        "pricePerSqm": None,
        "compCount": 0,
        "confidence": "none",
        "radiusM": radius,
        "widened": False,
        "comps": [],
        "adjustments": adjustments,
        "excluded": excluded,
        "bmvPct": None,
        "priceToCompsPct": None,
        "band": None,
    }
    if not usable:
        return empty

    subject_area = subject.get("floorAreaSqm")
    with_area = [row for row in usable if row.get("floorSqm")]
    method = "weighted_median"
    price_per_sqm = None
    end_value = None
    if subject_area and len(with_area) >= 3:
        rates = [float(row["soldPrice"]) / float(row["floorSqm"]) for row in with_area]
        price_per_sqm = sum(rates) / len(rates)
        end_value = r0(price_per_sqm * float(subject_area))
        method = "price_per_sqm"
        adjustments.append(
            f"End value is the average £{r0(price_per_sqm):,} per m² across {len(with_area)} comps, times {subject_area:g} m²."
        )
    else:
        if not with_area:
            adjustments.append("No comp reported a floor area, so the value is a weighted median of sold prices.")
        weighted = []
        for row in usable:
            weight = similarity_weight(row, subject, radius_m=radius, months=months)
            row["weight"] = weight
            weighted.append({"value": float(row["soldPrice"]), "weight": weight})
        raw = weighted_median(weighted)
        if len(usable) >= params["minComps"] and raw is not None:
            end_value = r0(raw)
        method = "weighted_median"

    for row in usable:
        row["weight"] = row.get("weight") or similarity_weight(row, subject, radius_m=radius, months=months)

    prices = sorted(float(row["soldPrice"]) for row in usable)
    if len(prices) >= 4:
        def _q(q):
            pos = (len(prices) - 1) * q
            base = int(math.floor(pos))
            rest = pos - base
            nxt = prices[base + 1] if base + 1 < len(prices) else prices[base]
            return prices[base] + rest * (nxt - prices[base])
        med = _median(prices) or 0
        dispersion = ((_q(0.75) - _q(0.25)) / med * 100) if med else None
    else:
        dispersion = None
    count = len(usable)
    if count < params["minComps"]:
        confidence = "none" if count == 0 else "low"
        end_value = None
        adjustments.append(f"Only {count} comp(s) — below the {params['minComps']} needed for a valuation.")
    else:
        tight = dispersion is not None and dispersion <= 25
        loose = dispersion is not None and dispersion <= 45
        if count >= 8 and tight:
            confidence = "high"
        elif count >= 5 and (loose or dispersion is None):
            confidence = "medium"
        else:
            confidence = "low"
    if count < params["idealComps"]:
        adjustments.append(f"{count} sold comparables is under the ideal {params['idealComps']}.")

    asking = subject.get("askingPrice")
    bmv = bmv_check(end_value, asking) if end_value else None
    published = []
    for row in sorted(usable, key=lambda item: item["weight"], reverse=True):
        published.append({
            "address": row.get("address") or "",
            "soldPrice": r0(row["soldPrice"]),
            "soldDate": str(row.get("soldDate") or "")[:10],
            "floorAreaSqm": None if row.get("floorSqm") is None else r2(row["floorSqm"]),
            "similarity": similarity_band(row["weight"]),
            "distanceM": r0(row.get("distanceM") or 0),
            "source": row.get("source") or "property_sales",
        })
    return {
        "methodologyVersion": METHODOLOGY_VERSION,
        "endValue": end_value,
        "method": method,
        "pricePerSqm": None if price_per_sqm is None else r0(price_per_sqm),
        "compCount": count,
        "confidence": confidence,
        "radiusM": radius,
        "widened": bool(subject.get("_widened")),
        "comps": published,
        "adjustments": adjustments,
        "excluded": excluded,
        "bmvPct": None if not bmv else bmv["bmvPct"],
        "priceToCompsPct": None if not bmv else bmv["priceToCompsPct"],
        "band": None if not bmv else bmv["band"],
    }


def choose_radius(comps: list[dict], *, widen: bool, today: date | None = None) -> tuple[list[dict], float, bool]:
    params = load_params()["comps"]
    today = today or date.today()
    radii = [params["startRadiusM"], *params["widenRadiiM"]] if widen else [params["startRadiusM"]]
    chosen: list[dict] = []
    used = radii[0]
    for index, radius in enumerate(radii):
        chosen = []
        for comp in comps:
            if float(comp.get("distanceM") or 0) > radius:
                continue
            if _months_between(str(comp.get("soldDate") or ""), today) > params["soldWithinMonths"]:
                continue
            chosen.append(comp)
        used = radius
        if len(chosen) >= params["idealComps"] or not widen:
            return chosen, used, index > 0
    return chosen, used, used != params["startRadiusM"]


def value_subject(subject: dict, comps: list[dict], *, widen: bool = False, today: date | None = None, epc_lookup=None) -> dict:
    """Apply radius rules, optional EPC floor areas, then value."""
    chosen, radius, widened = choose_radius(comps, widen=widen, today=today)
    enriched = []
    for comp in chosen:
        row = dict(comp)
        if not _floor_sqm(row) and epc_lookup is not None:
            area = epc_lookup(row.get("postcode"), row.get("address"))
            if area:
                row["floorAreaSqm"] = area
                row["source"] = row.get("source") or "epc"
        enriched.append(row)
    subject = dict(subject)
    subject["_widened"] = widened
    result = value_from_comps(subject, enriched, today=today, radius_m=radius)
    result["widened"] = widened
    result["radiusM"] = radius
    if widened:
        result["adjustments"].append(f"Search widened to {radius:.0f} m because fewer than 6 comps were inside 400 m.")
    return result


def postcode_is_full(postcode: str | None) -> bool:
    return bool(_FULL_POSTCODE.match((postcode or "").upper().strip()))
