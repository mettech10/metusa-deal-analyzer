"""POST /v1/tax/transaction — additive endpoint over calculate_transaction_tax."""

from __future__ import annotations

from datetime import date

from flask import jsonify, request

from tax_rules.nation import resolve_nation
from tax_rules.transaction_tax import NATIONS, TransactionTaxError, calculate_transaction_tax


def handle_transaction(fetch_country=None):
    body = request.get_json(silent=True) or {}
    try:
        price = float(body.get("price"))
    except (TypeError, ValueError):
        return jsonify({"error": "price is required and must be a number"}), 400

    as_of = None
    if body.get("as_of"):
        try:
            as_of = date.fromisoformat(str(body["as_of"]))
        except ValueError:
            return jsonify({"error": "as_of must be YYYY-MM-DD"}), 400

    nation = (body.get("nation") or "").strip().lower() or None
    nation_source = "request"
    extra_notes: list[str] = []
    if nation is None and body.get("postcode"):
        nation = resolve_nation(str(body["postcode"]), fetch_country=fetch_country)
        nation_source = "postcode"
    if nation is None:
        nation = "england"
        nation_source = "default"
        extra_notes.append("Nation could not be resolved; defaulted to England. Confirm the nation.")
    if nation not in NATIONS:
        return jsonify({"error": f"nation must be one of {', '.join(NATIONS)}"}), 400

    try:
        result = calculate_transaction_tax(price, nation, body.get("buyer") or {}, as_of=as_of)
    except TransactionTaxError as exc:
        return jsonify({"error": str(exc)}), 400
    result["nation_source"] = nation_source
    result["notes"] = extra_notes + result["notes"]
    return jsonify(result), 200
