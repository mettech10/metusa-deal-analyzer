"""POST /v1/comps/value."""

from __future__ import annotations

from datetime import date

from flask import jsonify, request

from common.auth import client_key, optional_user
from common.flags import comps_widen_radius, engine_enabled
from common.http import api_error, feature_disabled
from common.rate_limit import allow
from finder.comps import postcode_is_full, value_subject

_provider = None


def set_comp_provider(provider) -> None:
    global _provider
    _provider = provider


def register_comps(app, limiter=None) -> None:
    def limited(rule):
        def deco(fn):
            if limiter is None:
                return fn
            return limiter.limit(rule)(fn)
        return deco

    @app.route("/v1/comps/value", methods=["POST"])
    @limited("30 per minute")
    def comps_value():
        if not engine_enabled():
            return feature_disabled("Comparables")
        if not allow(f"comps:{client_key()}", 30):
            return api_error("rate_limited", "Too many comparable requests. Try again in a minute.", 429)
        _user, err = optional_user()
        if err:
            return err
        if not request.is_json:
            return api_error("invalid_json", "Send a JSON object.", 400)
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not body.get("postcode"):
            return api_error("validation_error", "postcode is required.", 422)
        comps = []
        if _provider is not None:
            comps = _provider(body) or []
        elif postcode_is_full(body.get("postcode")):
            comps = []
        try:
            bedrooms = int(body.get("bedrooms") or 0)
        except (TypeError, ValueError):
            return api_error("validation_error", "bedrooms must be a number.", 422)
        result = value_subject(
            {
                "postcode": body.get("postcode"),
                "propertyType": body.get("propertyType"),
                "bedrooms": bedrooms,
                "floorAreaSqm": body.get("floorAreaSqm"),
                "askingPrice": body.get("askingPrice"),
                "lat": body.get("lat"),
                "lng": body.get("lng"),
            },
            comps,
            widen=comps_widen_radius(),
            today=date.today(),
        )
        return jsonify(result), 200
