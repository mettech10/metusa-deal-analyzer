"""POST /v1/lending/icr — additive endpoint over lending.icr.calculate_icr."""

from __future__ import annotations

from flask import jsonify, request

from lending.icr import IcrError, calculate_icr

_FIX = {"2": 2, "3": 3, "5": 5, "variable": None}


def handle_icr():
    body = request.get_json(silent=True) or {}
    missing = [k for k in ("rent_pcm", "purchase_price_or_value", "pay_rate") if body.get(k) is None]
    if missing:
        return jsonify({"error": f"missing: {', '.join(missing)}"}), 422
    fix_raw = body.get("fix_years", 2)
    fix_years = _FIX.get(str(fix_raw).lower(), fix_raw) if fix_raw is not None else None
    try:
        result = calculate_icr(
            body["rent_pcm"],
            body["purchase_price_or_value"],
            body["pay_rate"],
            loan=body.get("loan"),
            max_ltv=body.get("max_ltv"),
            fix_years=None if fix_years is None else float(fix_years),
            borrower=body.get("borrower", "basic_rate"),
            icr_override=body.get("icr_override"),
            profile=body.get("profile"),
        )
    except (IcrError, TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 422
    return jsonify(result), 200
