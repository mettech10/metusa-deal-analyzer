"""POST /v1/engine/* and GET /v1/engine/methodology."""

from __future__ import annotations

import logging

from flask import jsonify, request

from common.auth import client_key, optional_user
from common.flags import engine_enabled
from common.http import api_error, feature_disabled
from common.rate_limit import allow
from engine.analyse import analyse
from engine.sdlt import sdlt_check
from methodology import ENGINE_VERSION, METHODOLOGY_VERSION, load_params

logger = logging.getLogger(__name__)


def _body() -> dict | None:
    if not request.is_json:
        return None
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else None


def _analyse_one(item: dict) -> dict:
    raw = item.get("input")
    if not isinstance(raw, dict):
        raise ValueError("input must be an object")
    backend = item.get("backend") if isinstance(item.get("backend"), dict) else None
    options = item.get("options") if isinstance(item.get("options"), dict) else {}
    valuation = None
    if options.get("includeComps") and isinstance(item.get("valuation"), dict):
        valuation = item["valuation"]
    return analyse(raw, backend=backend, valuation=valuation)


def register_engine(app, limiter=None) -> None:
    def limited(rule):
        def deco(fn):
            if limiter is None:
                return fn
            return limiter.limit(rule)(fn)
        return deco

    @app.route("/v1/engine/analyse", methods=["POST"])
    @limited("30 per minute")
    def engine_analyse():
        if not engine_enabled():
            return feature_disabled("The deal engine")
        if not allow(f"engine:{client_key()}", 30):
            return api_error("rate_limited", "Too many engine requests. Try again in a minute.", 429)
        _user, err = optional_user()
        if err:
            return err
        body = _body()
        if body is None:
            return api_error("invalid_json", "Send a JSON object.", 400)
        try:
            payload = _analyse_one(body)
        except ValueError as exc:
            return api_error("validation_error", str(exc), 422)
        except Exception:
            logger.exception("engine analyse failed")
            return api_error("internal_error", "The engine could not complete that analysis.", 500)
        return jsonify(payload), 200

    @app.route("/v1/engine/analyse/batch", methods=["POST"])
    @limited("30 per minute")
    def engine_batch():
        if not engine_enabled():
            return feature_disabled("The deal engine")
        if not allow(f"engine:{client_key()}", 30):
            return api_error("rate_limited", "Too many engine requests. Try again in a minute.", 429)
        _user, err = optional_user()
        if err:
            return err
        body = _body()
        if body is None:
            return api_error("invalid_json", "Send a JSON object.", 400)
        items = body.get("items")
        if not isinstance(items, list):
            return api_error("validation_error", "items must be a list.", 422)
        if len(items) > 10:
            return api_error("validation_error", "A batch can contain at most 10 items.", 422)
        out = []
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                out.append({"id": None, "ok": False, "error": {"code": "validation_error", "message": "Each item needs an id."}})
                continue
            try:
                out.append({"id": str(item["id"]), "ok": True, "data": _analyse_one(item)})
            except ValueError as exc:
                out.append({"id": str(item["id"]), "ok": False, "error": {"code": "validation_error", "message": str(exc)}})
            except Exception:
                logger.exception("engine batch item failed")
                out.append({"id": str(item["id"]), "ok": False, "error": {"code": "internal_error", "message": "That item could not be analysed."}})
        return jsonify({"items": out}), 200

    @app.route("/v1/engine/sdlt", methods=["POST"])
    @limited("30 per minute")
    def engine_sdlt():
        if not engine_enabled():
            return feature_disabled("The deal engine")
        if not allow(f"engine:{client_key()}", 30):
            return api_error("rate_limited", "Too many engine requests. Try again in a minute.", 429)
        _user, err = optional_user()
        if err:
            return err
        body = _body()
        if body is None:
            return api_error("invalid_json", "Send a JSON object.", 400)
        try:
            price = float(body.get("price"))
        except (TypeError, ValueError):
            return api_error("validation_error", "price must be a number.", 422)
        if price < 0:
            return api_error("validation_error", "price cannot be negative.", 422)
        payload = sdlt_check(
            price,
            body.get("buyerType") or "additional",
            body.get("rateType") or "residential",
            body.get("jurisdiction") or "england",
            investment=True,
        )
        return jsonify(payload), 200

    @app.route("/v1/engine/methodology", methods=["GET"])
    def engine_methodology():
        if not engine_enabled():
            return feature_disabled("The deal engine")
        body = {"methodologyVersion": METHODOLOGY_VERSION, "engineVersion": ENGINE_VERSION, "params": load_params()}
        response = jsonify(body)
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response, 200
