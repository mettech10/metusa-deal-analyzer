"""Hand-checked methodology cases. Money within £1, percentages within 0.05."""

from __future__ import annotations

import json
from pathlib import Path

from engine.analyse import analyse
from engine.checks import (
    affordability,
    contingency_amount,
    hmo_income,
    refinance75,
    rent_to_rent,
    sa_break_even,
)
from engine.sdlt import sdlt_check
from methodology import METHODOLOGY_VERSION, load_params

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "fixtures" / "golden" / "methodology_v1.json").read_text())
MONEY = CASES["tolerance"]["money"]
PERCENT = CASES["tolerance"]["percent"]


def _close(actual, expected, *, percent=False):
    if isinstance(expected, bool) or isinstance(actual, bool):
        assert actual is expected
        return
    if isinstance(expected, str):
        assert actual == expected
        return
    limit = PERCENT if percent or (isinstance(expected, float) and abs(expected) < 100 and expected != int(expected)) else MONEY
    if isinstance(expected, int) and abs(expected) >= 100:
        limit = MONEY
    assert abs(float(actual) - float(expected)) <= limit, f"{actual} vs {expected}"


def test_params_include_every_published_number():
    params = load_params()
    blob = json.dumps(params)
    for number in (
        "25", "75", "5", "6", "10", "15", "35", "3000", "20", "92",
        "125", "145", "5.5", "500", "40000", "85", "70", "55", "40",
        "400", "800", "1600", "3",
    ):
        assert number in blob, number
    assert params["methodologyVersion"] == METHODOLOGY_VERSION
    assert params["defaults"]["depositPct"] == 25
    assert params["defaults"]["interestRatePct"] == 5
    assert params["defaults"]["shortStayInterestRatePct"] == 6
    assert params["defaults"]["managementSingleLetPct"] == 10
    assert params["defaults"]["managementHmoPct"] == 15
    assert params["defaults"]["maintenanceAndVoidsPct"] == 10
    assert params["defaults"]["insuranceBasicLetMonthly"] == 35
    assert params["defaults"]["legalFees"] == 3000
    assert params["defaults"]["shortStayCommissionPct"] == 15
    assert params["defaults"]["channelManagerMonthly"] == 35
    assert params["defaults"]["refinanceLtvPct"] == 75
    assert params["defaults"]["contingencyPct"] == 20
    assert params["defaults"]["contingencyUncertainPct"] == 25
    assert params["defaults"]["hmoOccupancyPct"] == 92
    assert params["targets"]["cashRoiPct"] == 20
    assert params["targets"]["bmvPct"] == 20
    assert params["affordability"]["icrBasicOrCompanyPct"] == 125
    assert params["affordability"]["icrHigherRatePct"] == 145
    assert params["affordability"]["stressRatePct"] == 5.5
    assert params["affordability"]["hmoRoomRentHaircutPct"] == 10
    assert params["rentToRent"]["minMonthlyProfit"] == 500
    assert params["rentToRent"]["minMarginPct"] == 20
    assert params["rentToRent"]["maxPaybackMonths"] == 6
    assert params["shortStay"]["breakEvenOccupancyPct"] == 50
    assert params["sdlt"]["additionalDwellingPct"] == [5, 7, 10, 15, 17]
    assert params["sdlt"]["surchargeFloor"] == 40000
    assert params["hmoTrafficLights"]["noiMarginPct"]["greenMin"] == 35
    assert params["hmoTrafficLights"]["noiMarginPct"]["amberMin"] == 25
    assert params["hmoTrafficLights"]["netYieldPct"] == {"greenMin": 8, "amberMin": 6}
    assert params["hmoTrafficLights"]["cashOnCashPct"] == {"greenMin": 15, "amberMin": 10}
    assert [row["min"] for row in params["scoreBands"]] == [85, 70, 55, 40, 25, 0]
    assert params["marketplaceBadge"]["Good Deal"] == "Good"
    assert params["marketplaceBadge"]["Fair Deal"] == "Fair"
    assert params["marketplaceBadge"]["Poor Deal"] == "Poor"
    assert params["scoring"]["cashRoiFullPointsAtPct"] == 20
    assert params["scoring"]["grossYieldPoints"] == 0
    assert params["comps"]["startRadiusM"] == 400
    assert params["comps"]["idealComps"] == 6
    assert params["comps"]["minComps"] == 3


def test_single_let_and_hmo_screens():
    for case in CASES["cases"]:
        if case["kind"] != "screen":
            continue
        result = analyse(case["input"])
        results = result["results"]
        expect = case["expect"]
        if "interestMonthly" in expect:
            _close(results["monthlyMortgagePayment"], expect["interestMonthly"])
        if "cashflowMonthly" in expect:
            _close(results["monthlyCashFlow"], expect["cashflowMonthly"])
        if "cashflowAnnual" in expect:
            _close(results["annualCashFlow"], expect["cashflowAnnual"])
        if "sdlt" in expect:
            _close(results["sdltAmount"], expect["sdlt"])
        if "moneyIn" in expect:
            _close(results["totalCapitalRequired"], expect["moneyIn"])
        if "cashRoi" in expect:
            _close(result["checks"]["cashRoi"]["value"], expect["cashRoi"], percent=True)
        if "cashRoiPass" in expect:
            assert result["checks"]["cashRoi"]["pass"] is expect["cashRoiPass"]
        lights = result["checks"].get("hmoTrafficLights")
        if "noiMonthly" in expect:
            assert lights is not None
            _close(lights["noi"], expect["noiMonthly"])
            _close(lights["noiMarginPct"], expect["noiMarginPct"], percent=True)
            assert lights["noiMargin"] == expect["noiMargin"]
            _close(lights["netYieldPct"], expect["netYieldPct"], percent=True)
            assert lights["netYield"] == expect["netYield"]
            assert lights["cashOnCash"] == expect["cashOnCash"]
        if "costsMonthly" in expect:
            _close(results["monthlyExpenses"], expect["costsMonthly"])


def test_refinance_cases():
    for case in CASES["cases"]:
        if case["kind"] != "refinance":
            continue
        result = refinance75(**case["input"])
        expect = case["expect"]
        for key in ("totalCost", "loanAt75", "cashReleased", "moneyLeftIn", "roiOnMoneyLeftIn"):
            if key in expect:
                _close(result[key], expect[key], percent=key.startswith("roi"))
        if "roiInfinite" in expect:
            assert result["roiInfinite"] is expect["roiInfinite"]
        if "pass" in expect:
            assert result["pass"] is expect["pass"]
        by_pct = {row["pctOfEndValue"]: row["profit"] for row in result["flipStack"]}
        if "flip100" in expect:
            _close(by_pct[100], expect["flip100"])
        if "flip90" in expect:
            _close(by_pct[90], expect["flip90"])


def test_sdlt_rows():
    case = next(item for item in CASES["cases"] if item["id"] == "sdlt")
    for row in case["rows"]:
        result = sdlt_check(row["price"], row["buyerType"])
        if "amount" in row:
            _close(result["amount"], row["amount"])
        assert result["needsAdviserCheck"] is row["needsAdviserCheck"]
        assert result["method"] == "marginal"
        if "regime" in row:
            assert result["regime"] == row["regime"]


def test_affordability_hmo_income_r2r_sa_and_contingency():
    afford = next(item for item in CASES["cases"] if item["kind"] == "affordability")
    got = affordability(**afford["input"])
    for key, value in afford["expect"].items():
        if key == "binding":
            assert got[key] == value
        else:
            _close(got[key], value)
    income = next(item for item in CASES["cases"] if item["kind"] == "hmo-income")
    got = hmo_income(**income["input"])
    for key, value in income["expect"].items():
        if isinstance(value, str):
            assert got[key] == value
        else:
            _close(got[key], value, percent=key.endswith("Pct"))
    r2r = next(item for item in CASES["cases"] if item["kind"] == "r2r")
    for label in ("fail", "pass"):
        got = rent_to_rent(**r2r[label])
        expect = r2r[f"{label}Expect"]
        for key, value in expect.items():
            if isinstance(value, bool):
                assert got["pass"] is value if key == "pass" else all(got["tests"].values()) is value
            else:
                _close(got[key], value, percent=key.endswith("Pct") or key == "paybackMonths")
        if label == "pass":
            assert all(got["tests"].values())
        else:
            assert not any(got["tests"].values())
    stay = next(item for item in CASES["cases"] if item["kind"] == "sa")
    got = sa_break_even(**stay["input"])
    for key, value in stay["expect"].items():
        if isinstance(value, bool):
            assert got[key] is value
        else:
            _close(got[key], value)
    works = next(item for item in CASES["cases"] if item["kind"] == "contingency")
    assert contingency_amount(works["works"])["amount"] == works["expect"]
