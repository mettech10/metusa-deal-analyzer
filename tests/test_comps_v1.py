"""Sold-comp rules: 400 m start, price per square metre, no value below 3 comps."""

from __future__ import annotations

import os
from datetime import date

os.environ.setdefault("FLASK_ENV", "testing")

from finder.comps import value_subject  # noqa: E402

TODAY = date(2026, 12, 7)
RATES = [1950, 2100, 2050, 2200, 2000]


def _comps(rates=RATES, distance=120, area=1):
    return [
        {
            "address": f"{index} Example Street",
            "soldPrice": rate * area,
            "soldDate": "2026-06-01",
            "floorAreaSqm": area,
            "distanceM": distance,
            "bedrooms": 3,
            "propertyType": "terraced",
            "source": "property_sales",
        }
        for index, rate in enumerate(rates, start=1)
    ]


def test_price_per_sqm_bmv_and_under_six_flag():
    result = value_subject(
        {"floorAreaSqm": 85, "askingPrice": 140000, "bedrooms": 3, "propertyType": "terraced"},
        _comps(),
        widen=False,
        today=TODAY,
    )
    assert result["methodologyVersion"] == "2026.12-v1"
    assert result["method"] == "price_per_sqm"
    assert result["pricePerSqm"] == 2060
    assert result["endValue"] == 175100
    assert result["bmvPct"] == 20.05
    assert result["priceToCompsPct"] == 79.95
    assert result["band"] == "strong"
    assert result["radiusM"] == 400
    assert result["widened"] is False
    assert any("under the ideal 6" in line for line in result["adjustments"])
    assert result["comps"][0]["similarity"] in {1, 2, 3, 4, 5}
    assert "image" not in result["comps"][0]


def test_fewer_than_three_is_not_valued_and_widen_is_opt_in():
    far = _comps(rates=[2000, 2100], distance=900)
    near = _comps(rates=[2000], distance=100)
    stayed = value_subject({"floorAreaSqm": 80, "bedrooms": 2}, near + far, widen=False, today=TODAY)
    assert stayed["endValue"] is None
    assert stayed["radiusM"] == 400
    assert stayed["widened"] is False
    widened = value_subject({"floorAreaSqm": 80, "bedrooms": 2}, near + far, widen=True, today=TODAY)
    assert widened["widened"] is True
    assert widened["radiusM"] in {800, 1600}
