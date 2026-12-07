"""GET /v1/memory and POST /v1/internal/memory/upsert."""

from __future__ import annotations

from flask import jsonify, request

from common.auth import require_user
from common.http import api_error
from common.internal_auth import check_internal_auth
from memory.store import get_memory_store
from methodology import METHODOLOGY_VERSION


def register_memory(app, limiter=None) -> None:
    @app.route("/v1/memory", methods=["GET"])
    def memory_get():
        user, err = require_user()
        if err:
            return err
        scope = request.args.get("scope") or ""
        subject = request.args.get("subjectId") or ""
        kind = request.args.get("kind") or None
        if scope not in {"user", "deal"} or not subject:
            return api_error("validation_error", "scope must be user or deal, and subjectId is required.", 422)
        if scope == "user" and subject != str(user["id"]):
            return api_error("forbidden", "You can only read your own memory.", 403)
        items = get_memory_store().get(scope, subject, kind=kind, user_id=str(user["id"]))
        return jsonify({"items": items, "methodologyVersion": METHODOLOGY_VERSION}), 200

    @app.route("/v1/internal/memory/upsert", methods=["POST"])
    def memory_upsert():
        auth = check_internal_auth()
        if auth:
            return auth
        if not request.is_json:
            return api_error("invalid_json", "Send a JSON object.", 400)
        body = request.get_json(silent=True) or {}
        items = body.get("items")
        if not isinstance(items, list) or not items:
            return api_error("validation_error", "items must be a non-empty list.", 422)
        cleaned = []
        for item in items:
            if not isinstance(item, dict):
                return api_error("validation_error", "Each item must be an object.", 422)
            for field in ("scope", "subject_id", "kind", "key"):
                if not item.get(field) and not item.get(_camel(field)):
                    return api_error("validation_error", f"{field} is required.", 422)
            cleaned.append({
                "scope": item.get("scope"),
                "subject_id": item.get("subject_id") or item.get("subjectId"),
                "user_id": item.get("user_id") or item.get("userId"),
                "kind": item.get("kind"),
                "key": item.get("key"),
                "content": item.get("content") or {},
                "summary": item.get("summary"),
                "source": item.get("source") or "pipeline",
                "confidence": item.get("confidence"),
                "methodology_version": item.get("methodology_version") or item.get("methodologyVersion") or METHODOLOGY_VERSION,
                "expires_at": item.get("expires_at") or item.get("expiresAt"),
            })
        saved = get_memory_store().upsert(cleaned)
        return jsonify({"items": saved}), 200


def _camel(field: str) -> str:
    parts = field.split("_")
    return parts[0] + "".join(part.title() for part in parts[1:])
