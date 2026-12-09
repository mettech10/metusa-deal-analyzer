"""
P1-02: Flask uses the same score scale as the front end.

The boundary table is the same one as dealcheck-uk
__tests__/scoreBands.test.ts. If you change a band, change both.
"""
import math
import re
from pathlib import Path

import pytest

from scoring.bands import (
    SCORE_BANDS,
    band_from_total,
    score_colour_hex,
    verdict_from_score,
)

# Reuse the offline stubs and fixture translation from the calculation tests.
from tests.test_calculations import (  # noqa: F401  (autouse fixture)
    FIXTURES,
    _patch_external,
    _to_engine_input,
)

ROOT = Path(__file__).resolve().parent.parent

BOUNDARIES = [
    (100, "Exceptional", "teal", "PROCEED"),
    (85, "Exceptional", "teal", "PROCEED"),
    (84, "Good Deal", "green", "PROCEED"),
    (70, "Good Deal", "green", "PROCEED"),
    (69, "Fair Deal", "amber", "REVIEW"),
    (55, "Fair Deal", "amber", "REVIEW"),
    (54, "Marginal", "orange", "REVIEW"),
    (40, "Marginal", "orange", "REVIEW"),
    (39, "Weak Deal", "red", "AVOID"),
    (25, "Weak Deal", "red", "AVOID"),
    (24, "Poor Deal", "red", "AVOID"),
    (0, "Poor Deal", "red", "AVOID"),
]


@pytest.mark.parametrize("total,label,colour,verdict", BOUNDARIES)
def test_boundaries(total, label, colour, verdict):
    assert band_from_total(total) == {"label": label, "colour": colour}
    assert verdict_from_score(total) == verdict


@pytest.mark.parametrize("bad", [math.nan, math.inf * 0, None, "n/a"])
def test_bad_input_falls_to_lowest_band(bad):
    assert band_from_total(bad)["label"] == "Poor Deal"
    assert verdict_from_score(bad) == "AVOID"


def test_colour_never_improves_as_score_falls():
    order = ["red", "orange", "amber", "green", "teal"]
    prev = len(order)
    for total in range(100, -1, -1):
        rank = order.index(band_from_total(total)["colour"])
        assert rank <= prev
        prev = rank
        assert re.fullmatch(r"#[0-9a-f]{6}", score_colour_hex(total))


def test_bands_sorted_and_reachable():
    mins = [b["min"] for b in SCORE_BANDS]
    assert mins == sorted(mins, reverse=True)
    for band in SCORE_BANDS[:-1]:
        assert band_from_total(band["min"])["label"] == band["label"]


def test_no_score_threshold_literals_left_in_app_py():
    """Score → label/verdict/colour lives in scoring/bands.py only."""
    src = (ROOT / "app.py").read_text()
    pattern = re.compile(
        r"\b(?:score|deal_score|flip_score|dev_score|r2sa_score)\s*(?:>=|>|<=|<)\s*\d{2}\b"
    )
    assert pattern.findall(src) == []


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f["name"] for f in FIXTURES])
def test_analyze_deal_verdict_follows_score(fixture):
    import app as app_module

    result = app_module.analyze_deal(_to_engine_input(fixture["input"]))
    score = result["deal_score"]
    assert result["verdict"] == verdict_from_score(score)
    assert result["deal_score_label"] == band_from_total(score)["label"]
    assert result["scoreBand"] == band_from_total(score)["label"]
    assert result["scoreColour"] == band_from_total(score)["colour"]
    assert result["metric_gate"] in {"PROCEED", "REVIEW", "AVOID"}


def test_golden_btl_verdict_matches_front_end_rule():
    """£215k BTL golden fixture: Flask verdict == FE verdictFromScore(score)."""
    import app as app_module

    result = app_module.analyze_deal({
        "dealType": "BTL", "purchasePrice": 215000, "monthlyRent": 1150,
        "deposit": 25, "interestRate": 5.5, "voidWeeks": 2,
        "managementFeePercent": 10, "maintenancePercent": 8, "insurance": 350,
        "legalFees": 1500, "valuationFee": 500, "buyerType": "additional",
        "address": "Test", "postcode": "M14 5AA", "bedrooms": 3,
        "property_type": "terraced",
    })
    score = result["deal_score"]
    fe_verdict = "PROCEED" if score >= 70 else "REVIEW" if score >= 40 else "AVOID"
    assert result["verdict"] == fe_verdict


def test_strategy_sub_score_labels_use_bands():
    import app as app_module

    flip = next(f for f in FIXTURES if f["input"].get("strategy") in ("Flip", "FLIP"))
    result = app_module.analyze_deal(_to_engine_input(flip["input"]))
    labels = {b["label"] for b in SCORE_BANDS}
    assert result["flip_metrics"]["flipVerdict"] in labels


def test_analyze_endpoint_verdict_follows_score():
    """End to end over HTTP: POST /analyze returns verdict == verdict_from_score(score)."""
    import app as app_module

    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    client = app_module.app.test_client()
    resp = client.post("/analyze", json={
        "dealType": "BTL", "purchasePrice": 215000, "monthlyRent": 1150,
        "deposit": 25, "interestRate": 5.5, "buyerType": "additional",
        "address": "Test", "postcode": "M14 5AA", "bedrooms": 3,
        "property_type": "terraced",
    })
    assert resp.status_code == 200, resp.get_json()
    results = resp.get_json()["results"]
    assert results["verdict"] == verdict_from_score(results["deal_score"])
    assert results["scoreBand"] == band_from_total(results["deal_score"])["label"]
