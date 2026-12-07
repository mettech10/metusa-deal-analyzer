"""JSON error shape for the v1 engine, memory, marketplace and feedback APIs."""

from __future__ import annotations

from flask import jsonify


def api_error(code: str, message: str, status: int):
    return jsonify({"error": {"code": code, "message": message}}), status


def feature_disabled(feature: str):
    return api_error("feature_disabled", f"{feature} is not enabled.", 404)
