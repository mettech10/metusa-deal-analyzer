"""POST /v1/feedback. Writes beta_feedback and a deal-scope memory row."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone

from flask import jsonify, request

from common.auth import require_user
from common.http import api_error
from common.rate_limit import allow
from memory.store import get_memory_store
from methodology import METHODOLOGY_VERSION

_lock = threading.Lock()
_rows: list[dict] = []

_RATINGS = {"positive", "negative"}
_TARGETS = {"analysis", "marketplace_deal", "advisor_message"}


def reset_feedback() -> None:
    with _lock:
        _rows.clear()


def feedback_rows() -> list[dict]:
    with _lock:
        return [dict(row) for row in _rows]


def _testing() -> bool:
    return os.environ.get("FLASK_ENV", "").lower() in {"testing", "test"} or os.environ.get("FEEDBACK_FORCE_MEMORY") == "1"


def register_feedback(app, limiter=None) -> None:
    def limited(rule):
        def deco(fn):
            if limiter is None:
                return fn
            return limiter.limit(rule)(fn)
        return deco

    @app.route("/v1/feedback", methods=["POST"])
    @limited("20 per minute")
    def post_feedback():
        user, err = require_user()
        if err:
            return err
        if not allow(f"feedback:{user['id']}", 20):
            return api_error("rate_limited", "Too much feedback in a short time. Try again in a minute.", 429)
        if not request.is_json:
            return api_error("invalid_json", "Send a JSON object.", 400)
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return api_error("invalid_json", "Send a JSON object.", 400)
        rating = body.get("rating")
        target = body.get("targetType") or body.get("target_type")
        if rating not in _RATINGS:
            return api_error("validation_error", "rating must be positive or negative.", 422)
        if target not in _TARGETS:
            return api_error("validation_error", "targetType is not recognised.", 422)
        comment = body.get("comment")
        if comment is not None:
            comment = str(comment)
            if len(comment) > 1000:
                return api_error("validation_error", "comment must be 1000 characters or fewer.", 422)
        row = {
            "id": str(uuid.uuid4()),
            "user_id": str(user["id"]),
            "rating": rating,
            "comment": comment,
            "strategy": body.get("strategy"),
            "target_type": target,
            "target_id": body.get("targetId") or body.get("target_id"),
            "methodology_version": body.get("methodologyVersion") or body.get("methodology_version") or METHODOLOGY_VERSION,
            "score_total": body.get("scoreTotal") if body.get("scoreTotal") is not None else body.get("score_total"),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if _testing() or not (os.environ.get("SUPABASE_URL") or os.environ.get("SUPABASE_SERVICE_KEY")):
            with _lock:
                _rows.append(row)
        else:
            _insert_supabase(row)
        subject = str(row["target_id"] or row["id"])
        get_memory_store().upsert([{
            "scope": "deal",
            "subject_id": subject,
            "user_id": row["user_id"],
            "kind": "feedback",
            "key": row["id"],
            "content": {
                "rating": row["rating"],
                "comment": row["comment"],
                "strategy": row["strategy"],
                "target_type": row["target_type"],
                "created_at": row["created_at"],
            },
            "summary": (comment or rating)[:180],
            "source": "user",
            "methodology_version": row["methodology_version"],
        }])
        return jsonify({"id": row["id"]}), 201


def _insert_supabase(row: dict) -> None:
    import requests
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
    response = requests.post(
        f"{url}/rest/v1/beta_feedback",
        json=row,
        headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Prefer": "return=minimal"},
        timeout=12,
    )
    if response.status_code >= 400:
        raise RuntimeError("feedback store failed")
