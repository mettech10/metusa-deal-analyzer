"""Publish screened listings into marketplace_deals.

The function is pure apart from the stores it is given. Summaries are a
one-line template. No model call. The card stores the listing's main photo
URL only; the bytes are not downloaded or re-hosted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from engine.analyse import analyse
from engine.scoring import band_from_total, marketplace_badge
from finder.comps import value_subject
from knowledge.registry import methodology_version, topic_for
from methodology import METHODOLOGY_VERSION

_STRATEGY = {
    "btl": "btl", "hmo": "hmo", "brr": "brrrr", "brrr": "brrrr", "brrrr": "brrrr",
    "flip": "flip", "r2sa": "sa", "sa": "sa", "r2r": "r2r", "development": "development",
}


def postcode_district(postcode: str | None) -> str:
    text = (postcode or "").upper().strip()
    if not text:
        return ""
    if " " in text:
        return text.split()[0]
    if len(text) > 3:
        return text[:-3]
    return text


def area_label(town: str | None, district: str) -> str:
    town_name = (town or "").strip()
    if town_name and district:
        return f"{town_name} {district}"
    return town_name or district or "Area not stated"


def _strategy_label(strategy: str, bedrooms: int | None) -> str:
    names = {"btl": "single let", "hmo": "HMO", "brrrr": "BRRR", "flip": "flip", "sa": "short stay", "r2r": "rent-to-rent", "development": "development"}
    name = names.get(strategy, strategy)
    if bedrooms:
        return f"{bedrooms}-bed {name}"
    return name


def one_line_summary(strategy: str, district: str, bedrooms: int | None, cash_roi, monthly, bmv) -> str:
    # The registry is the shared source for the methodology version on the row.
    _ = topic_for("core-screening")
    _ = methodology_version()
    parts = [f"{_strategy_label(strategy, bedrooms)} in {district}"]
    if cash_roi is not None:
        parts.append(f"{cash_roi}% cash ROI")
    if monthly is not None:
        parts.append(f"£{int(round(monthly)):,}/month")
    if bmv is not None:
        if bmv >= 0:
            parts.append(f"{bmv}% below sold comps")
        else:
            parts.append(f"{abs(bmv)}% above sold comps")
    return " · ".join(parts)


def listing_image_url(listing: dict) -> str | None:
    """First http(s) photo URL on the listing. Galleries are not copied."""

    def one(value):
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("https://") or text.startswith("http://"):
                return text[:2000]
            return None
        if isinstance(value, dict):
            for key in ("url", "srcUrl", "src", "image_url", "imageUrl"):
                found = one(value.get(key))
                if found:
                    return found
        return None

    for key in (
        "image_url", "imageUrl", "main_image", "mainImage", "heroImage",
        "thumbnailUrl", "thumbnail", "photo",
    ):
        found = one(listing.get(key))
        if found:
            return found
    for key in ("images", "image_urls", "imageUrls", "photos"):
        raw = listing.get(key)
        if isinstance(raw, list):
            for item in raw:
                found = one(item)
                if found:
                    return found
        else:
            found = one(raw)
            if found:
                return found
    return None


def _form_from_listing(listing: dict) -> dict:
    """Allowlisted deal fields. The photo URL is read separately."""
    strategy = _STRATEGY.get(str(listing.get("strategy") or listing.get("investment_type") or "btl").lower(), "btl")
    engine_kind = {"brrrr": "brr", "sa": "r2sa"}.get(strategy, strategy)
    rent = listing.get("monthly_rent") or listing.get("monthlyRent") or listing.get("rent_pcm") or 0
    return {
        "investmentType": engine_kind,
        "purchasePrice": listing.get("asking_price") or listing.get("price") or listing.get("purchasePrice") or 0,
        "monthlyRent": rent,
        "bedrooms": listing.get("bedrooms") or 0,
        "postcode": listing.get("postcode") or "",
        "propertyType": listing.get("property_type") or listing.get("propertyType") or "house",
        "roomCount": listing.get("room_count") or listing.get("bedrooms"),
        "avgRoomRate": listing.get("avg_room_rate"),
        "buyerType": "additional",
        "arv": listing.get("arv"),
        "floorAreaSqm": listing.get("floor_area_sqm"),
    }


def decide_gate(card: dict, *, source_type: str, article4_active: bool, licensing: str | None, cash_roi, refinance_computed: bool) -> tuple[str, str | None]:
    reasons = []
    if float(card.get("score") or 0) < 55:
        reasons.append("score below 55")
    if source_type == "finder" and (card.get("bmv_pct") is None or float(card["bmv_pct"]) < 20):
        reasons.append("below-market-value is under 20% of sold comps")
    if card.get("comp_confidence") not in {"medium", "high"}:
        reasons.append("comparable confidence is not medium or high")
    if any(flag.get("severity") == "deal_killer" for flag in card.get("flags") or []):
        reasons.append("a deal-killer flag is set")
    if card.get("strategy") == "hmo" and article4_active:
        reasons.append("Article 4 is active for an HMO")
    if licensing == "required and unknown":
        reasons.append("licensing is required and unknown")
    if cash_roi is None and not refinance_computed:
        reasons.append("neither cash ROI nor the refinance check was computed")
    if reasons:
        return "held", "; ".join(reasons)
    return "live", None


def _as_datetime(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def run_publish(candidates: list[dict], existing: list[dict], *, now: datetime | None = None, widen: bool = False, comp_sets: dict | None = None, expire_missing: bool = True) -> dict:
    """Screen candidates and return marketplace rows, memory rows and counts.

    ``candidates`` are already the active listings (status active, seen within
    14 days). ``existing`` are current marketplace rows. Each row keeps one
    main photo URL (``image_url``) and ``image_source`` of listing, streetview
    or placeholder. ``expire_missing`` is false when the caller has no
    candidate source, so an empty list does not retire the live board.
    """
    now = now or datetime.now(timezone.utc)
    comp_sets = comp_sets or {}
    considered = 0
    published = 0
    held = 0
    rows = []
    memory_rows = []
    active_refs = set()
    for listing in candidates:
        considered += 1
        ref = str(listing.get("id") or listing.get("source_ref") or "")
        active_refs.add(ref)
        form = _form_from_listing(listing)
        district = postcode_district(listing.get("postcode") or listing.get("postcode_district"))
        comps = comp_sets.get(ref) or listing.get("comps") or []
        valuation = value_subject(
            {
                "postcode": listing.get("postcode"),
                "propertyType": form["propertyType"],
                "bedrooms": form["bedrooms"],
                "floorAreaSqm": form.get("floorAreaSqm") or listing.get("floor_area_sqm"),
                "askingPrice": form["purchasePrice"],
                "lat": listing.get("lat"),
                "lng": listing.get("lng"),
            },
            comps,
            widen=widen,
            today=now.date(),
        )
        if valuation.get("endValue") and not form.get("arv"):
            form["arv"] = valuation["endValue"]
        backend = {"article_4": listing.get("article_4") or {}}
        result = analyse(form, backend=backend, valuation=valuation)
        strategy = _STRATEGY.get(form["investmentType"], form["investmentType"])
        cash = result["checks"]["cashRoi"]
        bmv = result["checks"].get("bmv") or {}
        refi = result["checks"].get("refinance75")
        score = result["score"]
        badge = marketplace_badge(band_from_total(score["total"])["label"])
        flags = result["flags"]
        lat = listing.get("lat")
        lng = listing.get("lng")
        image_url = listing_image_url(listing)
        if image_url:
            image_source = "listing"
        elif lat is not None and lng is not None:
            image_source = "streetview"
        else:
            image_source = "placeholder"
        image_kind = "streetview" if lat is not None and lng is not None else "placeholder"
        summary = one_line_summary(
            strategy, district, form.get("bedrooms"),
            cash.get("value"), result["results"].get("monthlyCashFlow"), bmv.get("bmvPct"),
        )
        card = {
            "source_type": listing.get("source_type") or "finder",
            "source_ref": ref,
            "property_id": listing.get("property_id"),
            "strategy": strategy,
            "area_label": area_label(listing.get("town"), district),
            "postcode_district": district,
            "lat": lat,
            "lng": lng,
            "asking_price": form["purchasePrice"],
            "end_value": valuation.get("endValue"),
            "bmv_pct": bmv.get("bmvPct"),
            "money_in": result["results"].get("totalCapitalRequired"),
            "monthly_cashflow": result["results"].get("monthlyCashFlow"),
            "cash_roi_pct": cash.get("value"),
            "gross_yield_pct": result["results"].get("grossYield"),
            "score": score["total"],
            "score_label": score["label"],
            "badge": badge,
            "comp_count": valuation.get("compCount"),
            "comp_confidence": valuation.get("confidence"),
            "summary": summary,
            "gates": {"checks": result["checks"]},
            "flags": flags,
            "image_url": image_url,
            "image_source": image_source,
            "image_kind": image_kind,
            "methodology_version": METHODOLOGY_VERSION,
        }
        status, reason = decide_gate(
            {
                "score": score["total"],
                "bmv_pct": bmv.get("bmvPct"),
                "comp_confidence": valuation.get("confidence"),
                "flags": flags,
                "strategy": strategy,
            },
            source_type=card["source_type"],
            article4_active=bool((listing.get("article_4") or {}).get("is_article_4")),
            licensing=listing.get("licensing"),
            cash_roi=cash.get("value"),
            refinance_computed=refi is not None,
        )
        card["status"] = status
        card["held_reason"] = reason
        if status == "live":
            published += 1
        else:
            held += 1
        rows.append(card)
        memory_rows.append({
            "scope": "deal",
            "subject_id": ref,
            "user_id": None,
            "kind": "analysis_snapshot",
            "key": "latest",
            "content": {"results": result["results"], "score": score["total"], "methodologyVersion": METHODOLOGY_VERSION},
            "summary": summary,
            "source": "finder",
            "methodology_version": METHODOLOGY_VERSION,
        })
        memory_rows.append({
            "scope": "deal",
            "subject_id": ref,
            "user_id": None,
            "kind": "gate_result",
            "key": "publish",
            "content": {"status": status, "reason": reason},
            "summary": reason or "Passed the publish gates.",
            "source": "finder",
            "methodology_version": METHODOLOGY_VERSION,
        })
    expired = 0
    expired_ids = []
    cutoff = now - timedelta(days=30)
    if expire_missing:
        for row in existing:
            ref = str(row.get("source_ref") or "")
            seen = _as_datetime(row.get("first_seen"))
            gone = ref not in active_refs
            old = seen is not None and seen < cutoff and gone
            if row.get("status") == "live" and (gone or old):
                expired += 1
                expired_ids.append(row.get("id"))
    log = {
        "agent": "MarketplacePublish",
        "status": "ok",
        "considered": considered,
        "published": published,
        "held": held,
        "expired": expired,
        "methodology_version": METHODOLOGY_VERSION,
        "ran_at": now.isoformat(),
    }
    return {
        "considered": considered,
        "published": published,
        "held": held,
        "expired": expired,
        "expiredIds": expired_ids,
        "rows": rows,
        "memory": memory_rows,
        "log": log,
        "methodologyVersion": METHODOLOGY_VERSION,
    }
