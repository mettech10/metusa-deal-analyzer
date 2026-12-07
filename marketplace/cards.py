"""Marketplace card shape.

``image.source`` is listing, then streetview, then placeholder. ``image.url``
is the listing's own photo URL when the source is listing. The API does not
re-host the file.
"""

from __future__ import annotations


def _http_url(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("https://") or text.startswith("http://"):
        return text[:2000]
    return None


def image_from_row(row: dict) -> dict:
    """Resolve the card image. A stored URL wins over coordinates."""
    url = _http_url(row.get("image_url"))
    lat = row.get("lat")
    lng = row.get("lng")
    has_coords = lat is not None and lng is not None
    if url:
        source = "listing"
    elif has_coords:
        source = "streetview"
        url = None
    else:
        source = "placeholder"
        url = None
    return {
        "source": source,
        "kind": source,
        "url": url,
        "lat": lat,
        "lng": lng,
    }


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
        "image": image_from_row(row),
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
