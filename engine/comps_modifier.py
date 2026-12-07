"""Comps adjustment applied after score_deal. High confidence only, capped at ±5."""

from __future__ import annotations

from engine.scoring import band_from_total

MAX_ADJUSTMENT = 5
_BANDS = ((20, 5), (12, 3), (6, 1), (-5, 0), (-12, -3), (float("-inf"), -5))


def compute_comps_adjustment(valuation: dict | None, *, has_critical_flags: bool = False) -> dict:
    if not valuation:
        return {"applied": False, "points": 0, "reason": "No comparable valuation available"}
    if valuation.get("confidence") != "high":
        return {
            "applied": False,
            "points": 0,
            "reason": f"Comp confidence is {valuation.get('confidence')} ({valuation.get('compCount')} comps) — score unchanged",
        }
    discount = valuation.get("discountToArvPct")
    if discount is None or valuation.get("arv") is None:
        return {"applied": False, "points": 0, "reason": "No end value or asking price to compare"}
    points = 0
    for minimum, awarded in _BANDS:
        if discount >= minimum:
            points = awarded
            break
    points = max(-MAX_ADJUSTMENT, min(MAX_ADJUSTMENT, points))
    if points == 0:
        return {"applied": False, "points": 0, "reason": f"Asking price is in line with comparables ({discount:.1f}% vs end value)"}
    if points > 0 and has_critical_flags:
        return {
            "applied": False,
            "points": 0,
            "reason": f"{discount:.1f}% below comparables, but the deal carries a critical flag — no bonus applied",
        }
    direction = "below" if points > 0 else "above"
    return {
        "applied": True,
        "points": points,
        "reason": (
            f"{abs(discount):.1f}% {direction} comparable value "
            f"(end value £{int(valuation['arv']):,} from {valuation.get('compCount')} comps, high confidence) "
            f"→ {'+' if points > 0 else ''}{points}"
        ),
    }


def apply_comps_modifier(score: dict, valuation: dict | None) -> dict:
    adjustment = compute_comps_adjustment(valuation, has_critical_flags=bool(score.get("criticalFlags")))
    if not adjustment["applied"]:
        updated = dict(score)
        updated["compsAdjustment"] = adjustment
        return updated
    total = max(0, min(100, score["total"] + adjustment["points"]))
    band = band_from_total(total)
    return {
        **score,
        "total": total,
        "label": band["label"],
        "colour": band["colour"],
        "warnings": [*(score.get("warnings") or []), f"Comparables: {adjustment['reason']}"],
        "compsAdjustment": adjustment,
    }
