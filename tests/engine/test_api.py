"""Contract shape of the engine routes."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("FLASK_ENV", "testing")
os.environ["ENGINE_V1_ENABLED"] = "true"

from common.rate_limit import reset_rate_limits  # noqa: E402
from engine.scoring import score_btl, score_hmo  # noqa: E402

USER = {"id": "11111111-1111-1111-1111-111111111111", "email": "a@metalyzi.co.uk"}

RESULT_KEYS = {
    "sdltAmount", "sdltBreakdown", "totalPurchaseCost", "totalCapitalRequired", "depositAmount",
    "mortgageAmount", "monthlyMortgagePayment", "annualMortgageCost", "grossYield", "netYield",
    "monthlyIncome", "monthlyExpenses", "monthlyCashFlow", "annualCashFlow", "cashOnCashReturn",
    "annualRunningCosts", "monthlyRunningCosts", "fiveYearProjection",
}
SCORE_KEYS = {"total", "label", "colour", "categories", "warnings", "criticalFlags"}
TOP_KEYS = {"methodologyVersion", "engineVersion", "results", "score", "assumptions", "checks", "flags"}


@pytest.fixture
def client(monkeypatch):
    import app as app_module
    import common.auth as auth

    monkeypatch.setattr(auth, "fetch_supabase_user", lambda token: USER if token == "token" else None)
    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    reset_rate_limits()
    return app_module.app.test_client()


def _deal():
    return {
        "input": {
            "investmentType": "btl",
            "purchasePrice": 150000,
            "monthlyRent": 900,
            "depositPercentage": 25,
            "interestRate": 5,
            "mortgageType": "interest-only",
            "purchaseType": "mortgage",
            "managementFeePercent": 10,
            "maintenancePercent": 10,
            "legalFees": 3000,
            "surveyCosts": 0,
            "insurance": 0,
            "voidWeeks": 0,
            "buyerType": "additional",
            "bedrooms": 2,
        }
    }


def test_analyse_contract(client):
    response = client.post("/v1/engine/analyse", json=_deal())
    assert response.status_code == 200
    body = response.get_json()
    assert set(body) == TOP_KEYS
    assert body["methodologyVersion"] == "2026.12-v1"
    assert body["engineVersion"] == "flask-engine-1"
    assert RESULT_KEYS <= set(body["results"])
    assert set(body["score"]) == SCORE_KEYS
    assert set(body["checks"]["cashRoi"]) == {"value", "target", "pass", "basis"}
    assert body["checks"]["cashRoi"]["basis"] == "annual_cashflow_over_money_in"
    assert body["checks"]["cashRoi"]["target"] == 20
    sdlt = body["checks"]["sdlt"]
    assert set(sdlt) >= {"amount", "method", "regime", "needsAdviserCheck"}
    assert sdlt["method"] == "marginal"
    assert body["assumptions"]
    assert {"key", "label", "value", "source"} <= set(body["assumptions"][0])


def test_batch_and_sdlt_and_methodology(client):
    batch = client.post("/v1/engine/analyse/batch", json={"items": [{"id": "a", **_deal()}, {"id": "b", "input": "nope"}]})
    assert batch.status_code == 200
    items = batch.get_json()["items"]
    assert items[0]["ok"] is True and set(items[0]["data"]) == TOP_KEYS
    assert items[1]["ok"] is False and items[1]["error"]["code"] == "validation_error"
    too_many = client.post("/v1/engine/analyse/batch", json={"items": [{"id": str(i), **_deal()} for i in range(11)]})
    assert too_many.status_code == 422
    sdlt = client.post("/v1/engine/sdlt", json={"price": 200000, "buyerType": "additional"})
    assert sdlt.status_code == 200
    assert sdlt.get_json()["amount"] == 11500
    page = client.get("/v1/engine/methodology")
    assert page.status_code == 200
    assert "max-age=3600" in page.headers["Cache-Control"]
    assert page.get_json()["params"]["methodologyVersion"] == "2026.12-v1"


def test_bad_token_and_disabled_engine(client, monkeypatch):
    denied = client.post("/v1/engine/analyse", json=_deal(), headers={"Authorization": "Bearer nope"})
    assert denied.status_code == 401
    assert denied.get_json()["error"]["code"] == "unauthorised"
    monkeypatch.setenv("ENGINE_V1_ENABLED", "false")
    hidden = client.post("/v1/engine/analyse", json=_deal())
    assert hidden.status_code == 404
    assert hidden.get_json()["error"]["code"] == "feature_disabled"


def test_cash_roi_scores_full_marks_at_20_percent_and_gross_yield_scores_nothing():
    base = {
        "strategy": "btl", "grossYield": 12, "monthlyCashflow": 0, "mortgageLtv": 75,
        "purchasePrice": 150000, "sdlt": 8000, "totalCapitalRequired": 50000,
        "tenure": "freehold", "bedrooms": 3, "condition": "good", "article4Status": "none",
    }
    high = score_btl({**base, "cashOnCashRoi": 20})
    low = score_btl({**base, "cashOnCashRoi": 0})
    high_roi = next(factor for factor in high["categories"][0]["factors"] if factor["name"] == "Cash ROI on money in")
    gross = next(factor for factor in high["categories"][0]["factors"] if factor["maxScore"] == 0)
    assert high_roi["score"] == 23 and high_roi["maxScore"] == 23
    assert gross["score"] == 0
    low_roi = next(factor for factor in low["categories"][0]["factors"] if factor["name"] == "Cash ROI on money in")
    assert low_roi["score"] == 0
    hmo = score_hmo({**base, "strategy": "hmo", "cashOnCashRoi": 20, "numberOfRooms": 5})
    hmo_roi = next(factor for factor in hmo["categories"][0]["factors"] if factor["name"] == "Cash ROI on money in")
    assert hmo_roi["score"] == 20 and hmo_roi["maxScore"] == 20
