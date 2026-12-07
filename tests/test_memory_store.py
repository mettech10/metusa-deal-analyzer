"""In-memory unified store, and the advisor reading it."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("FLASK_ENV", "testing")
os.environ["ADVISOR_ENABLED"] = "true"
os.environ["ADVISOR_FORCE_MEMORY"] = "1"

from advisor.context import load_user_deal, memory_context_for  # noqa: E402
from advisor.store import reset_memory_store  # noqa: E402
from memory.store import get_memory_store, reset_memory_store as reset_items  # noqa: E402

USER = "11111111-1111-1111-1111-111111111111"
DEAL = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


@pytest.fixture
def client(monkeypatch):
    import app as app_module
    import common.auth as auth

    reset_memory_store()
    monkeypatch.setattr(auth, "fetch_supabase_user", lambda token: {"id": USER, "email": "a@metalyzi.co.uk"} if token == "token" else None)
    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    return app_module.app.test_client()


def test_upsert_and_get_round_trip():
    reset_items()
    store = get_memory_store()
    store.upsert([{
        "scope": "user",
        "subject_id": USER,
        "user_id": USER,
        "kind": "profile",
        "key": "facts",
        "content": {"areas": ["Manchester"]},
        "summary": "Looks in Manchester",
        "source": "advisor",
        "methodology_version": "2026.12-v1",
    }])
    rows = store.get("user", USER, kind="profile", user_id=USER)
    assert rows[0]["content"]["areas"] == ["Manchester"]
    assert rows[0]["methodology_version"] == "2026.12-v1"
    again = store.upsert([{
        "scope": "user", "subject_id": USER, "user_id": USER, "kind": "profile", "key": "facts",
        "content": {"areas": ["Leeds"]}, "summary": "Now Leeds", "source": "advisor",
    }])
    assert again[0]["id"] == rows[0]["id"]
    assert store.get("user", USER, user_id="someone-else") == []


def test_memory_route_is_own_rows_only(client):
    reset_items()
    secret = os.environ.get("INTERNAL_CRON_SECRET")
    os.environ["INTERNAL_CRON_SECRET"] = "cron-secret"
    try:
        saved = client.post(
            "/v1/internal/memory/upsert",
            json={"items": [{
                "scope": "user", "subject_id": USER, "user_id": USER, "kind": "profile", "key": "facts",
                "content": {"budget": "200000"}, "summary": "Budget noted", "source": "user",
            }]},
            headers={"X-Cron-Secret": "cron-secret"},
        )
        assert saved.status_code == 200
        own = client.get(f"/v1/memory?scope=user&subjectId={USER}", headers={"Authorization": "Bearer token"})
        assert own.status_code == 200
        assert own.get_json()["items"][0]["content"]["budget"] == "200000"
        other = client.get(f"/v1/memory?scope=user&subjectId={USER}", headers={"Authorization": "Bearer other"})
        assert other.status_code == 401
        forbidden = client.get(
            "/v1/memory?scope=user&subjectId=22222222-2222-2222-2222-222222222222",
            headers={"Authorization": "Bearer token"},
        )
        assert forbidden.status_code == 403
    finally:
        if secret is None:
            os.environ.pop("INTERNAL_CRON_SECRET", None)
        else:
            os.environ["INTERNAL_CRON_SECRET"] = secret


def test_advisor_reads_profile_platform_and_marketplace_cards():
    store = reset_memory_store()
    items = get_memory_store()
    items.upsert([
        {
            "scope": "platform", "subject_id": "M14", "user_id": None, "kind": "benchmark", "key": "yield",
            "content": {"strategy": "hmo"}, "summary": "HMO yields in M14 are above the national figure.",
            "source": "pipeline", "methodology_version": "2026.12-v1",
        },
        {
            "scope": "deal", "subject_id": DEAL, "user_id": None, "kind": "gate_result", "key": "publish",
            "content": {"status": "live"}, "summary": "Passed the publish gates.",
            "source": "finder", "methodology_version": "2026.12-v1",
        },
    ])
    store.seed_marketplace_deal({
        "id": DEAL,
        "status": "live",
        "strategy": "hmo",
        "area_label": "Manchester M14",
        "postcode_district": "M14",
        "asking_price": 180000,
        "end_value": 230000,
        "bmv_pct": 21.7,
        "monthly_cashflow": 640,
        "cash_roi_pct": 18.4,
        "gross_yield_pct": 12,
        "score": 72,
        "summary": "3-bed HMO in M14",
        "gates": {"checks": {"cashRoi": {"pass": False}}},
    })
    deal = load_user_deal(USER, DEAL)
    assert deal["source"] == "marketplace_deals"
    assert deal["address"] is None
    assert deal["engine"]["cashflow_monthly"] == 640
    context = memory_context_for(USER, deal)
    assert any("M14" in (row.get("summary") or "") for row in context["platform"])
    assert any(row["kind"] == "gate_result" for row in context["deal"])
