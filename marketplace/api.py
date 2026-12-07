"""Marketplace read routes and the internal publish route."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

from flask import jsonify, request

from common.auth import require_user
from common.flags import comps_widen_radius, disclaimer, marketplace_enabled
from common.http import api_error, feature_disabled
from common.internal_auth import check_internal_auth
from finder.pipeline import run_publish
from marketplace.cards import card_from_row, detail_from_row
from marketplace.store import get_marketplace_store, strip_photo_fields
from memory.store import get_memory_store
from methodology import METHODOLOGY_VERSION

_candidates: list[dict] = []
_existing_extra: list[dict] = []


def seed_publish_candidates(candidates: list[dict], existing: list[dict] | None = None) -> None:
    global _candidates, _existing_extra
    _candidates = list(candidates)
    _existing_extra = list(existing or [])


def reset_publish_candidates() -> None:
    seed_publish_candidates([])


def _cursor_decode(token: str | None) -> tuple[float, str] | None:
    if not token:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        payload = json.loads(raw)
        return float(payload["s"]), str(payload["i"])
    except (ValueError, KeyError, json.JSONDecodeError):
        return None


def _cursor_encode(score, deal_id) -> str:
    raw = json.dumps({"s": score, "i": deal_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode()


def register_marketplace(app, limiter=None) -> None:
    @app.route("/v1/marketplace/deals", methods=["GET"])
    def marketplace_list():
        if not marketplace_enabled():
            return feature_disabled("The marketplace")
        _user, err = require_user()
        if err:
            return err
        try:
            limit = int(request.args.get("limit") or 20)
        except ValueError:
            limit = 20
        limit = max(1, min(limit, 50))
        strategy = request.args.get("strategy") or None
        badge = request.args.get("badge") or None
        district = request.args.get("district") or None
        try:
            min_score = float(request.args.get("minScore")) if request.args.get("minScore") else None
        except ValueError:
            return api_error("validation_error", "minScore must be a number.", 422)
        rows = get_marketplace_store().list_live()
        filtered = []
        for row in rows:
            if strategy and row.get("strategy") != strategy:
                continue
            if badge and row.get("badge") != badge:
                continue
            if district and str(row.get("postcode_district") or "").upper() != district.upper():
                continue
            if min_score is not None and float(row.get("score") or 0) < min_score:
                continue
            filtered.append(strip_photo_fields(row))
        filtered.sort(key=lambda row: (-float(row.get("score") or 0), str(row.get("id"))))
        cursor = _cursor_decode(request.args.get("cursor"))
        if cursor:
            score, deal_id = cursor
            filtered = [
                row for row in filtered
                if float(row.get("score") or 0) < score or (float(row.get("score") or 0) == score and str(row.get("id")) > deal_id)
            ]
        page = filtered[:limit]
        next_cursor = None
        if len(filtered) > limit and page:
            last = page[-1]
            next_cursor = _cursor_encode(last.get("score"), last.get("id"))
        return jsonify({
            "deals": [card_from_row(row) for row in page],
            "nextCursor": next_cursor,
            "disclaimer": disclaimer(),
            "methodologyVersion": METHODOLOGY_VERSION,
        }), 200

    @app.route("/v1/marketplace/deals/<deal_id>", methods=["GET"])
    def marketplace_one(deal_id):
        if not marketplace_enabled():
            return feature_disabled("The marketplace")
        _user, err = require_user()
        if err:
            return err
        row = get_marketplace_store().get_live(deal_id)
        if not row:
            return api_error("not_found", "That deal is not on the marketplace.", 404)
        return jsonify({"deal": detail_from_row(strip_photo_fields(row)), "disclaimer": disclaimer()}), 200

    @app.route("/v1/internal/marketplace/publish", methods=["POST"])
    def marketplace_publish():
        if not marketplace_enabled():
            return feature_disabled("The marketplace")
        auth = check_internal_auth()
        if auth:
            return auth
        store = get_marketplace_store()
        existing = store.all_rows() + list(_existing_extra)
        seeded = list(_candidates)
        # An empty in-process seed is not "every listing has gone". Expiry
        # runs only when this process was given candidates to publish.
        result = run_publish(
            seeded,
            existing,
            now=datetime.now(timezone.utc),
            widen=comps_widen_radius(),
            expire_missing=bool(seeded),
        )
        for row in result["rows"]:
            store.upsert(row)
        for deal_id in result["expiredIds"]:
            if deal_id:
                store.mark(deal_id, status="expired")
        if result["memory"]:
            try:
                get_memory_store().upsert(result["memory"])
            except Exception:
                pass
        return jsonify({
            "considered": result["considered"],
            "published": result["published"],
            "held": result["held"],
            "expired": result["expired"],
            "expirySkipped": not bool(seeded),
            "methodologyVersion": result["methodologyVersion"],
        }), 200
