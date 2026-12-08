"""P2-03: BTL lender ICR stress module."""

import hashlib
import json
from pathlib import Path

import pytest

from lending import IcrError, calculate_icr, load_icr_params, stress_rate

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "icr_golden.json").read_text())


def run(inp):
    inp = dict(inp)
    return calculate_icr(inp.pop("rent_pcm"), inp.pop("purchase_price_or_value"), inp.pop("pay_rate"), **inp)


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=[c["name"] for c in GOLDEN["cases"]])
def test_golden(case):
    r = run(case["input"])
    for key, want in case["expect"].items():
        if isinstance(want, float) or isinstance(want, int) and not isinstance(want, bool):
            assert r[key] == pytest.approx(want, abs=1), key  # brief: within £1
            assert r[key] == pytest.approx(want, abs=0.01), key  # and exact to the penny
        else:
            assert r[key] == want, key
    assert r["rules_version"] == GOLDEN["rules_version"]


def test_icr_exactly_at_required_passes():
    # loan such that ICR == 125% exactly: 12,000 / (1.25 × 0.055)
    loan = 12000 / (1.25 * 0.055)
    r = calculate_icr(1000, 1_000_000, 0.035, loan=round(loan, 6))
    assert r["passes"] is True
    r = calculate_icr(1000, 1_000_000, 0.035, loan=loan + 1)
    assert r["passes"] is False


@pytest.mark.parametrize(
    "pay,fix,want",
    [(0.03, 2, 0.055), (0.035, 2, 0.055), (0.036, 2, 0.056), (0.045, 3, 0.065), (0.045, None, 0.065), (0.045, 5, 0.045), (0.06, 10, 0.06)],
)
def test_stress_rate(pay, fix, want):
    assert stress_rate(pay, fix) == pytest.approx(want)


def test_override_and_max_ltv_icr():
    r = calculate_icr(1000, 200000, 0.035, icr_override=1.6)
    assert r["required_icr"] == 1.6
    assert r["max_loan_icr"] == pytest.approx(12000 / (1.6 * 0.055), abs=0.01)
    assert r["max_ltv_icr"] == pytest.approx(r["max_loan_icr"] / 200000, abs=0.0001)
    assert any("overridden" in a for a in r["assumptions"])


def test_params_are_configurable_and_sourced():
    p = load_icr_params()
    prof = p["profiles"][p["default_profile"]]
    assert prof["required_icr"]["basic_rate"] == 1.25
    assert prof["stress_floor_rate"] == 0.055
    assert "bankofengland.co.uk" in p["source"]["url"]


@pytest.mark.parametrize(
    "args,kwargs",
    [
        ((0, 200000, 0.04), {}),
        ((-1, 200000, 0.04), {}),
        ((1000, 0, 0.04), {}),
        ((1000, 200000, -0.01), {}),
        ((1000, 200000, 0.04), {"borrower": "trust"}),
        ((1000, 200000, 0.04), {"max_ltv": 1.5}),
        ((1000, 200000, 0.04), {"profile": "nope"}),
        (("x", 200000, 0.04), {}),
    ],
)
def test_invalid_inputs(args, kwargs):
    with pytest.raises(IcrError):
        calculate_icr(*args, **kwargs)


@pytest.fixture()
def client():
    from app import app

    app.config["TESTING"] = True
    return app.test_client()


def test_endpoint(client):
    res = client.post("/v1/lending/icr", json={
        "rent_pcm": 800, "purchase_price_or_value": 200000, "pay_rate": 0.035, "fix_years": "2",
    })
    assert res.status_code == 200
    body = res.get_json()
    assert body["limited_by"] == "icr" and body["max_loan"] == pytest.approx(139636.36, abs=0.01)
    assert body["rules_version"] == GOLDEN["rules_version"]


def test_endpoint_variable_and_errors(client):
    res = client.post("/v1/lending/icr", json={"rent_pcm": 1000, "purchase_price_or_value": 200000, "pay_rate": 0.045, "fix_years": "variable"})
    assert res.get_json()["stress_rate"] == pytest.approx(0.065)
    assert client.post("/v1/lending/icr", json={"rent_pcm": 0, "purchase_price_or_value": 200000, "pay_rate": 0.04}).status_code == 422
    assert client.post("/v1/lending/icr", json={"rent_pcm": 1000, "purchase_price_or_value": 200000, "pay_rate": -1}).status_code == 422
    assert client.post("/v1/lending/icr", json={}).status_code == 422


# The frontend (dealcheck-uk lib/lending/icr-params.json) ships a byte-identical
# copy of this file and pins the same hash. Change both together.
ICR_PARAMS_SHA256 = "27e277cdf1d4e962a846d25fc82a7c0d75eafead11d0c3788e6415051225181f"


def test_params_file_hash_is_pinned_for_frontend_parity():
    path = Path(__file__).resolve().parent.parent / "lending" / "params.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == ICR_PARAMS_SHA256
