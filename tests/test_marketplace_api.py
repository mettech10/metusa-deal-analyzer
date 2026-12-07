"""Marketplace flag, gates, and the listing photo URL on a card."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("FLASK_ENV", "testing")

from common.rate_limit import reset_rate_limits  # noqa: E402
from finder.pipeline import decide_gate, run_publish  # noqa: E402
from marketplace.api import reset_publish_candidates, seed_publish_candidates  # noqa: E402
from marketplace.store import reset_marketplace_store  # noqa: E402

USER = {"id": "11111111-1111-1111-1111-111111111111", "email": "a@metalyzi.co.uk"}
_GALLERY = ("photos", "thumbnail", "picture", "portal", "images", "floorplans")


def _walk(node, path=""):
    """The card may carry one image.url. It must not carry a gallery."""
    if isinstance(node, dict):
        for key, value in node.items():
            lowered = key.lower()
            if lowered in _GALLERY or lowered.endswith("photos"):
                raise AssertionError(f"gallery field {path}.{key}")
            _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for item in node:
            _walk(item, path)


def _listing(**extra):
    row = {
        "id": "listing-1",
        "property_id": None,
        "strategy": "hmo",
        "asking_price": 100000,
        "monthly_rent": 4000,
        "bedrooms": 6,
        "room_count": 6,
        "postcode": "M14 5AA",
        "town": "Manchester",
        "lat": 53.45,
        "lng": -2.22,
        "floor_area_sqm": 85,
        "article_4": {"is_article_4": False, "known": True},
        "licensing": "not_required",
        "image_url": "https://portal.example/photo.jpg",
        "photos": ["https://portal.example/2.jpg"],
        "status": "active",
    }
    row.update(extra)
    return row


def _comps():
    return [
        {
            "address": f"{index} Sold Street",
            "soldPrice": rate,
            "soldDate": "2026-06-01",
            "floorAreaSqm": 1,
            "distanceM": 150,
            "bedrooms": 6,
            "propertyType": "terraced",
            "source": "property_sales",
        }
        for index, rate in enumerate([3200, 3300, 3100, 3400, 3250], start=1)
    ]


@pytest.fixture
def client(monkeypatch):
    import app as app_module
    import common.auth as auth

    monkeypatch.setenv("MARKETPLACE_ENABLED", "false")
    monkeypatch.setenv("MARKETPLACE_DISCLAIMER_STATUS", "pending_legal")
    monkeypatch.delenv("MARKETPLACE_DISCLAIMER_TEXT", raising=False)
    reset_marketplace_store()
    reset_publish_candidates()
    reset_rate_limits()
    monkeypatch.setattr(auth, "fetch_supabase_user", lambda token: USER if token == "token" else None)
    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    return app_module.app.test_client()


def test_flag_off_is_404(client):
    response = client.get("/v1/marketplace/deals", headers={"Authorization": "Bearer token"})
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "feature_disabled"


def test_gates_and_publish_keep_the_main_photo_url(client, monkeypatch):
    held = decide_gate(
        {"score": 40, "bmv_pct": 5, "comp_confidence": "low", "flags": [{"severity": "deal_killer"}], "strategy": "hmo"},
        source_type="finder", article4_active=True, licensing="required and unknown",
        cash_roi=None, refinance_computed=False,
    )
    assert held[0] == "held"
    passed = decide_gate(
        {"score": 80, "bmv_pct": 25, "comp_confidence": "high", "flags": [], "strategy": "hmo"},
        source_type="finder", article4_active=False, licensing="not_required",
        cash_roi=22, refinance_computed=True,
    )
    assert passed == ("live", None)

    listing = _listing()
    listing["comps"] = _comps()
    result = run_publish([listing], [], widen=False)
    assert result["considered"] == 1
    row = result["rows"][0]
    assert row["status"] == "live"
    assert row["image_url"] == "https://portal.example/photo.jpg"
    assert row["image_source"] == "listing"
    assert row["image_kind"] == "streetview"
    assert row["area_label"] == "Manchester M14"
    assert "photos" not in row
    assert "portal.example/2.jpg" not in json.dumps(row)

    monkeypatch.setenv("MARKETPLACE_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_CRON_SECRET", "cron-secret")
    seed_publish_candidates([listing])
    published = client.post("/v1/internal/marketplace/publish", headers={"X-Cron-Secret": "cron-secret"})
    assert published.status_code == 200
    body = published.get_json()
    assert body["published"] == 1
    assert body["methodologyVersion"] == "2026.12-v1"
    listed = client.get("/v1/marketplace/deals", headers={"Authorization": "Bearer token"})
    assert listed.status_code == 200
    payload = listed.get_json()
    assert payload["disclaimer"]["status"] == "pending_legal"
    assert payload["deals"][0]["image"] == {
        "source": "listing",
        "kind": "listing",
        "url": "https://portal.example/photo.jpg",
        "lat": 53.45,
        "lng": -2.22,
    }
    _walk(payload)
    assert "portal.example/2.jpg" not in json.dumps(payload)


def test_image_fallback_and_rejected_urls():
    from finder.pipeline import listing_image_url

    assert listing_image_url({"image_url": "javascript:alert(1)", "photos": ["https://cdn.example/a.jpg"]}) == "https://cdn.example/a.jpg"
    assert listing_image_url({"images": [{"srcUrl": "https://cdn.example/b.jpg"}]}) == "https://cdn.example/b.jpg"
    assert listing_image_url({"image_url": "not-a-url"}) is None

    coords = _listing(id="listing-coords")
    for key in ("image_url", "photos"):
        coords.pop(key, None)
    coords["comps"] = _comps()
    street = run_publish([coords], [], widen=False)["rows"][0]
    assert street["image_source"] == "streetview"
    assert street["image_url"] is None
    assert street["image_kind"] == "streetview"


def test_placeholder_without_coordinates_and_expired_when_listing_goes():
    listing = _listing(lat=None, lng=None, id="listing-2")
    listing.pop("image_url", None)
    listing.pop("photos", None)
    listing["comps"] = _comps()
    first = run_publish([listing], [], widen=False)
    assert first["rows"][0]["image_kind"] == "placeholder"
    assert first["rows"][0]["image_source"] == "placeholder"
    assert first["rows"][0]["image_url"] is None
    stored = {**first["rows"][0], "id": "deal-2", "source_ref": "listing-2", "status": "live", "first_seen": "2026-01-01T00:00:00+00:00"}
    second = run_publish([], [stored], widen=False)
    assert second["expired"] == 1
    assert "deal-2" in second["expiredIds"]
    kept = run_publish([], [stored], widen=False, expire_missing=False)
    assert kept["expired"] == 0


def test_empty_publish_does_not_expire_live_rows(client, monkeypatch):
    from marketplace.store import get_marketplace_store

    monkeypatch.setenv("MARKETPLACE_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_CRON_SECRET", "cron-secret")
    store = get_marketplace_store()
    store.upsert({
        "id": "deal-keep",
        "source_type": "finder",
        "source_ref": "gone-listing",
        "strategy": "btl",
        "area_label": "Manchester M14",
        "postcode_district": "M14",
        "asking_price": 100000,
        "score": 70,
        "score_label": "Fair",
        "badge": "Fair",
        "summary": "Kept",
        "status": "live",
        "image_kind": "placeholder",
        "image_source": "placeholder",
        "methodology_version": "2026.12-v1",
        "first_seen": "2026-01-01T00:00:00+00:00",
    })
    response = client.post("/v1/internal/marketplace/publish", headers={"X-Cron-Secret": "cron-secret"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["considered"] == 0
    assert body["expired"] == 0
    assert body["expirySkipped"] is True
    assert store.get_live("deal-keep") is not None
