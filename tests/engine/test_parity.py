"""The eight legacy fixtures through the new engine.

Fields that methodology 2026.12-v1 changes are listed in calculations.v1.json.
Every other expected field must match the legacy fixture to the penny.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.calculate import calculate_all
from engine.inputs import parse_input

ROOT = Path(__file__).resolve().parents[1]
LEGACY = json.loads((ROOT / "fixtures" / "calculations.json").read_text())["fixtures"]
OVERRIDES = json.loads((ROOT / "fixtures" / "calculations.v1.json").read_text())["overrides"]

_STRATEGY = {"BTL": "btl", "HMO": "hmo", "BRRRR": "brr", "Flip": "flip", "SA": "r2sa"}
_BUYER = {"investment": "additional", "first_time_buyer": "first-time", "standard": "standard"}


def _form(fi: dict) -> dict:
    data = {
        "investmentType": _STRATEGY[fi["strategy"]],
        "purchasePrice": fi["purchasePrice"],
        "monthlyRent": fi.get("monthlyRent", 0),
        "depositPercentage": fi.get("deposit", 25),
        "interestRate": fi.get("mortgageRate", 5),
        "mortgageType": "interest-only" if fi.get("repaymentType", "interest_only") != "repayment" else "repayment",
        "mortgageTerm": fi.get("mortgageTerm", 25),
        "voidWeeks": fi.get("voidWeeks", 0),
        "managementFeePercent": fi.get("managementFee", 10),
        "maintenancePercent": fi.get("maintenancePct", 10),
        "insurance": fi.get("insurance", 0),
        "groundRent": fi.get("groundRent", 0),
        "bills": fi.get("bills", 0),
        "legalFees": fi.get("legalFees", 1500),
        "surveyCosts": fi.get("survey", 500),
        "buyerType": _BUYER.get(fi.get("buyerType", "investment"), "additional"),
        "bedrooms": fi.get("bedrooms", 3),
        "refurbishmentBudget": fi.get("refurb", 0),
        "purchaseType": "mortgage",
    }
    if "numberOfRooms" in fi:
        data["roomCount"] = fi["numberOfRooms"]
        data["avgRoomRate"] = fi.get("rentPerRoom")
        data["monthlyRent"] = fi["numberOfRooms"] * fi.get("rentPerRoom", 0)
    if "hmoLicence" in fi:
        data["hmoLicenceCost"] = fi["hmoLicence"]
    if "arv" in fi:
        data["arv"] = fi["arv"]
    if "refinanceLtv" in fi:
        data["refinanceLTV"] = fi["refinanceLtv"]
    if "contingency" in fi:
        data["refurbContingencyPercent"] = fi["contingency"]
    if "agentFee" in fi:
        data["flipAgentFeePercent"] = fi["agentFee"]
    if "legalSale" in fi:
        data["flipSaleLegalFees"] = fi["legalSale"]
    if fi.get("strategy") == "SA":
        data["saOwnershipType"] = "own" if fi.get("ownershipType") == "owned" else "rent-to-sa"
        data["saNightlyRate"] = fi.get("nightlyRate")
        data["saOccupancyRate"] = fi.get("occupancyRate")
        data["saPlatformFeePercent"] = fi.get("platformFee")
        data["saCleaningCostPerStay"] = fi.get("cleaningPerStay")
        data["saAvgStaysPerMonth"] = fi.get("averageStayLength")
        data["saUtilitiesMonthly"] = fi.get("utilities")
        data["saManagementFeePercent"] = fi.get("managementFee")
        data["saMaintenancePercent"] = fi.get("maintenancePct")
        data["saInsuranceAnnual"] = fi.get("insurance")
        data["saChannelManagerMonthly"] = 0
    return data


def _actual(key: str, results: dict, parsed: dict):
    if key == "deposit_amount":
        return results["depositAmount"]
    if key == "mortgage_amount":
        return results["mortgageAmount"]
    if key == "monthly_mortgage":
        return results["monthlyMortgagePayment"]
    if key == "sdlt":
        return results["sdltAmount"]
    if key in {"annual_rent", "annual_gross_rent"}:
        monthly = results.get("hmoContractRentMonthly") or parsed.get("monthlyRent") or 0
        return monthly * 12
    if key == "gross_yield":
        return results["grossYield"]
    if key == "gross_monthly_rent":
        return results.get("hmoContractRentMonthly") or parsed.get("monthlyRent")
    if key == "refinance_amount":
        return results.get("refinancedMortgageAmount")
    if key == "refurb_cost":
        return results.get("flipRefurbTotal")
    if key == "monthly_revenue":
        return results.get("monthlyIncome")
    if key == "arv":
        return parsed.get("arv")
    return None


@pytest.mark.parametrize("fixture", LEGACY, ids=[item["name"] for item in LEGACY])
def test_fixture_matches_legacy_or_documented_v1(fixture):
    parsed, _assumptions = parse_input(_form(fixture["input"]))
    results = calculate_all(parsed)
    documented = OVERRIDES.get(fixture["name"], {})
    for key, expected in fixture["expected"].items():
        if key in documented:
            expected = documented[key]["value"]
            assert documented[key]["comment"]
        actual = _actual(key, results, parsed)
        assert actual is not None, key
        assert abs(float(actual) - float(expected)) <= 0.01, f"{fixture['name']} {key}: {actual} vs {expected}"
