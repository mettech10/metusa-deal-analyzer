"""Flask routes for the Deal Advisor.

Auth matches POST /v1/deals: Authorization Bearer <Supabase access token>,
validated with deals_api.fetch_supabase_user. CORS is the existing /v1/* rule.
"""

from __future__ import annotations

import inspect
import json
import logging
from functools import wraps

from flask import Response, jsonify, request

from advisor.errors import AdvisorError
from advisor.feature import advisor_enabled
from deals_api import fetch_supabase_user
from advisor.service import chat as chat_turn
from advisor.service import get_conversation as load_conversation
from advisor.service import list_conversations as load_conversations
from advisor.service import review as review_deal

logger = logging.getLogger(__name__)


def _bearer_token() -> str | None:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        return token or None
    return None


def authenticate():
    """Return (user, error_response). user is {id, email}."""
    token = _bearer_token()
    if not token:
        return None, (jsonify({
            "error": "unauthorised",
            "message": "Authorization: Bearer <supabase access token> is required",
        }), 401)
    user = fetch_supabase_user(token)
    if not user or not user.get("id"):
        return None, (jsonify({
            "error": "unauthorised",
            "message": "Invalid or expired access token",
        }), 401)
    return user, None


def _error_body(exc: AdvisorError):
    body = {"error": exc.code, "message": exc.message}
    body.update(exc.extra)
    return jsonify(body), exc.status


def _guard(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not advisor_enabled():
            return jsonify({
                "error": "advisor_disabled",
                "message": "Deal Advisor is not enabled.",
            }), 404
        user, err = authenticate()
        if err is not None:
            return err
        try:
            return fn(user, *args, **kwargs)
        except AdvisorError as exc:
            return _error_body(exc)
        except Exception:
            logger.exception("advisor request failed")
            return jsonify({
                "error": "internal_error",
                "message": "The advisor hit an unexpected error.",
            }), 500

    # Flask binds view arguments from the signature. `user` is injected here,
    # so it must not appear as a parameter Flask tries to fill from the URL.
    signature = inspect.signature(fn)
    parameters = [param for name, param in signature.parameters.items() if name != "user"]
    wrapped.__signature__ = signature.replace(parameters=parameters)
    return wrapped


def _json_body() -> dict | None:
    if not request.is_json:
        return None
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else None


def _sse(payload: dict) -> Response:
    reply = payload.get("reply") or ""
    meta = {
        "conversation_id": payload.get("conversation_id"),
        "flags": payload.get("flags") or [],
        "disclaimer": payload.get("disclaimer"),
        "deal_id": payload.get("deal_id"),
        "topics": payload.get("topics") or [],
    }

    def generate():
        yield "event: meta\ndata: " + json.dumps(meta) + "\n\n"
        step = 180
        for index in range(0, len(reply), step):
            chunk = reply[index:index + step]
            yield "event: delta\ndata: " + json.dumps({"text": chunk}) + "\n\n"
        yield "event: done\ndata: " + json.dumps({
            "conversation_id": payload.get("conversation_id"),
        }) + "\n\n"

    response = Response(generate(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response


def register_advisor(app, limiter=None) -> None:
    """Attach /v1/advisor/* . Routes exist even when the flag is off (they return 404)."""

    def limited(rule: str):
        def deco(fn):
            if limiter is None:
                return fn
            return limiter.limit(rule)(fn)
        return deco

    @app.route("/v1/advisor/chat", methods=["POST"])
    @limited("20 per minute")
    @_guard
    def advisor_chat(user):
        raw = request.get_data(cache=True) or b""
        if len(raw) > 32_000:
            return jsonify({
                "error": "validation_error",
                "message": "Request too large.",
            }), 413
        body = _json_body()
        if body is None:
            return jsonify({
                "error": "validation_error",
                "message": "Content-Type must be application/json with an object body.",
            }), 400
        payload = chat_turn(
            user,
            message=body.get("message") if isinstance(body.get("message"), str) else "",
            deal_id=body.get("deal_id") if isinstance(body.get("deal_id"), str) else None,
            conversation_id=body.get("conversation_id") if isinstance(body.get("conversation_id"), str) else None,
        )
        stream = body.get("stream") is True or str(body.get("stream") or "").lower() == "true"
        if stream:
            return _sse(payload)
        return jsonify(payload), 200

    @app.route("/v1/advisor/review", methods=["POST"])
    @limited("10 per minute")
    @_guard
    def advisor_review(user):
        body = _json_body()
        if body is None:
            return jsonify({
                "error": "validation_error",
                "message": "Content-Type must be application/json with an object body.",
            }), 400
        deal_id = body.get("deal_id") if isinstance(body.get("deal_id"), str) else None
        return jsonify(review_deal(user, deal_id)), 200

    @app.route("/v1/advisor/conversations", methods=["GET"])
    @limited("60 per minute")
    @_guard
    def advisor_list_conversations(user):
        try:
            limit = int(request.args.get("limit") or 50)
        except ValueError:
            limit = 50
        return jsonify(load_conversations(user, limit)), 200

    @app.route("/v1/advisor/conversations/<conversation_id>", methods=["GET"])
    @limited("60 per minute")
    @_guard
    def advisor_get_conversation(user, conversation_id):
        return jsonify(load_conversation(user, conversation_id)), 200
