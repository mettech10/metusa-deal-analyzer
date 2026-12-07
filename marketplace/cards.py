"""Marketplace card shape. The image is a kind plus coordinates, never a photo URL."""

from __future__ import annotations


def card_from_row(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "strategy": row.get("strategy"),
        "areaLabel": row.get("area_label"),
        "postcodeDistrict": row.get("postcode_district"),
        "askingPrice": row.get("asking_price"),
        "endValue": row.get("end_value"),
        "bmvPct": row.get("bmv_pct"),
        "moneyIn": row.get("money_in"),
        "monthlyCashflow": row.get("monthly_cashflow"),
        "cashRoiPct": row.get("cash_roi_pct"),
        "grossYieldPct": row.get("gross_yield_pct"),
        "score": row.get("score"),
        "scoreLabel": row.get("score_label"),
        "badge": row.get("badge"),
        "compCount": row.get("comp_count"),
        "compConfidence": row.get("comp_confidence"),
        "summary": row.get("summary"),
        "flags": row.get("flags") or [],
        "image": {
            "kind": row.get("image_kind") or "placeholder",
            "lat": row.get("lat"),
            "lng": row.get("lng"),
        },
        "firstSeen": row.get("first_seen"),
        "methodologyVersion": row.get("methodology_version"),
    }


def detail_from_row(row: dict) -> dict:
    card = card_from_row(row)
    gates = row.get("gates") or {}
    checks = gates.get("checks") or {}
    card["checks"] = checks
    card["assumptions"] = gates.get("assumptions") or []
    return card
