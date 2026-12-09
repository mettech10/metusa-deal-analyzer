"""POST /v1/comps/stats — additive endpoint over comps.stats.comp_stats.

Body, either:
  {"comps": [{"value"|"price"|"rent": n, "date": "YYYY-MM-DD", ...}, ...],
   "half_life_months"?: n, "as_of"?: "YYYY-MM-DD"}
or, for sold prices only, fetch from HM Land Registry:
  {"postcode": "M14 5AA", "kind": "sold", "property_type"?, "bedrooms"?, ...}

Rental comps must be supplied by the caller: the only rental provider in
this service is a listings scrape, which /v1 does not expose.
"""

from __future__ import annotations

from typing import Callable

from flask import jsonify, request

from comps.stats import CompsError, comp_stats

MAX_COMPS = 500


def handle_stats(sold_fetcher: Callable[..., tuple[list, float | None]] | None = None):
    body = request.get_json(silent=True) or {}
    comps = body.get("comps")
    source = "caller"
    radius = None

    if comps is None:
        postcode = str(body.get("postcode") or "").strip().upper()
        kind = str(body.get("kind") or "sold").lower()
        if not postcode:
            return jsonify({"error": "provide comps, or postcode with kind 'sold'"}), 422
        if kind != "sold":
            return jsonify({"error": "only kind 'sold' can be fetched; supply rental comps in 'comps'"}), 422
        if sold_fetcher is None:
            return jsonify({"error": "sold-price provider unavailable"}), 503
        try:
            comps, radius = sold_fetcher(
                postcode,
                property_type=body.get("property_type"),
                property_type_detail=body.get("property_type_detail"),
                bedrooms=body.get("bedrooms"),
            )
        except ValueError as exc:  # bad postcode / parameters
            return jsonify({"error": str(exc)}), 422
        except Exception:  # provider failure → 502, never a stack trace
            return jsonify({"error": "sold-price provider failed"}), 502
        source = "land_registry"

    if not isinstance(comps, list):
        return jsonify({"error": "comps must be a list"}), 422
    if len(comps) > MAX_COMPS:
        return jsonify({"error": f"at most {MAX_COMPS} comps"}), 422
    try:
        result = comp_stats(comps, half_life_months=body.get("half_life_months"), as_of=body.get("as_of"))
    except CompsError as exc:
        return jsonify({"error": str(exc)}), 422
    result["source"] = source
    if radius is not None:
        result["radius_miles"] = radius
    return jsonify(result), 200
