"""P3-02: comparable statistics (comps/stats.py) and POST /v1/comps/stats."""

import pytest

from comps import CompsError, comp_stats, percentile


def test_brief_sample_removes_outlier():
    r = comp_stats([100, 110, 120, 130, 300])
    # Full-sample fences: p25=110, p75=130, IQR=20 → [80, 160]; 300 is out.
    assert r["outliers"] == [300] and r["outliers_removed"] == 1
    assert r["n"] == 4 and r["n_input"] == 5
    assert r["median"] == 115
    # Kept [100,110,120,130], type-7: p25 = 100 + 0.75·10, p75 = 120 + 0.25·10
    assert r["p25"] == 107.5 and r["p75"] == 122.5
    assert r["mean"] == 115
    assert r["valuation_range"] == {"low": 107.5, "mid": 115, "high": 122.5}
    assert r["confidence"] == "medium"


def test_percentile_matches_numpy_linear():
    vals = [1, 2, 3, 4, 10]
    # numpy.percentile(vals, [25, 50, 75]) == [2, 3, 4]
    assert [percentile(vals, q) for q in (0.25, 0.5, 0.75)] == [2, 3, 4]
    assert percentile([5.0], 0.75) == 5.0


def test_empty_list():
    r = comp_stats([])
    assert r["n"] == 0 and r["median"] is None and r["valuation_range"] is None
    assert r["confidence"] == "low"


def test_single_comp_low_confidence():
    r = comp_stats([{"price": 250000, "date": "2026-05-01"}])
    assert r["n"] == 1 and r["median"] == 250000 and r["p25"] == r["p75"] == 250000
    assert r["confidence"] == "low"
    assert r["from"] == r["to"] == "2026-05-01"


def test_two_comps_low_confidence_no_outlier_removal():
    r = comp_stats([100, 1000])
    assert r["n"] == 2 and r["outliers_removed"] == 0 and r["confidence"] == "low"


def test_all_equal_values():
    r = comp_stats([200000] * 6)
    assert r["outliers_removed"] == 0 and r["n"] == 6
    assert r["median"] == r["p25"] == r["p75"] == 200000 and r["iqr"] == 0
    assert r["confidence"] == "high"


def test_window_and_invalid_values():
    comps = [
        {"price": 210000, "date": "2025-11-02"},
        {"price": 200000, "date": "2026-06-30"},
        {"rent": 205000, "date": "2026-02-14"},
        {"price": -5},
        {"price": "n/a"},
        {"price": True},
    ]
    r = comp_stats(comps)
    assert r["n"] == 3 and r["invalid_dropped"] == 3
    assert (r["from"], r["to"]) == ("2025-11-02", "2026-06-30")


def test_recency_weighting():
    comps = [
        {"value": 100, "date": "2024-12-01"},  # 24 months old → weight 0.25
        {"value": 200, "date": "2026-12-01"},  # weight 1
    ]
    r = comp_stats(comps, half_life_months=12, as_of="2026-12-01")
    assert r["weighted_mean"] == pytest.approx((100 * 0.25 + 200) / 1.25, abs=0.05)  # 731 days ≈ 24.02 months
    assert r["weighted_median"] == 200
    assert r["mean"] == 150  # unweighted still returned


def test_bad_params():
    with pytest.raises(CompsError):
        comp_stats([1, 2, 3], half_life_months=0)
    with pytest.raises(CompsError):
        comp_stats([1, 2, 3], half_life_months=6, as_of="not-a-date")


@pytest.fixture
def client():
    from app import app

    app.config["TESTING"] = True
    return app.test_client()


def test_endpoint_with_comps(client):
    res = client.post("/v1/comps/stats", json={"comps": [100, 110, 120, 130, 300]})
    assert res.status_code == 200
    body = res.get_json()
    assert body["median"] == 115 and body["outliers_removed"] == 1 and body["source"] == "caller"


def test_endpoint_fetch_sold(client, monkeypatch):
    import app as app_module

    sales = [{"price": p, "date": d} for p, d in [(190000, "2026-01-10"), (200000, "2026-03-03"), (210000, "2026-08-20")]]
    monkeypatch.setattr(app_module.land_registry, "get_sold_prices_with_radius", lambda *a, **k: (sales, 0.5))
    res = client.post("/v1/comps/stats", json={"postcode": "M14 5AA", "kind": "sold"})
    assert res.status_code == 200
    body = res.get_json()
    assert body["source"] == "land_registry" and body["radius_miles"] == 0.5
    assert body["median"] == 200000 and body["to"] == "2026-08-20"


def test_endpoint_errors(client, monkeypatch):
    import app as app_module

    assert client.post("/v1/comps/stats", json={}).status_code == 422
    assert client.post("/v1/comps/stats", json={"postcode": "M14 5AA", "kind": "rent"}).status_code == 422
    assert client.post("/v1/comps/stats", json={"comps": "nope"}).status_code == 422
    assert client.post("/v1/comps/stats", json={"comps": [1] * 501}).status_code == 422
    assert client.post("/v1/comps/stats", json={"postcode": "NOT A POSTCODE", "kind": "sold"}).status_code == 422

    def boom(*a, **k):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(app_module.land_registry, "get_sold_prices_with_radius", boom)
    res = client.post("/v1/comps/stats", json={"postcode": "M14 5AA", "kind": "sold"})
    assert res.status_code == 502 and "upstream" not in res.get_data(as_text=True)
