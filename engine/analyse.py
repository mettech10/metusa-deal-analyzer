"""One analysis: results, score, assumptions, checks and flags."""

from __future__ import annotations

from engine.calculate import calculate_all
from engine.checks import (
    affordability,
    bmv_check,
    cash_roi,
    hmo_income,
    hmo_traffic_lights,
    refinance75,
    rent_to_rent,
    sa_break_even,
)
from engine.comps_modifier import apply_comps_modifier
from engine.inputs import parse_input
from engine.scoring import score_deal
from engine.scoring_input import build_scoring_input
from engine.sdlt import sdlt_check
from methodology import ENGINE_VERSION, METHODOLOGY_VERSION


def _flags_from_checks(checks: dict, score: dict) -> list[dict]:
    flags = []
    cash = checks.get("cashRoi") or {}
    if cash.get("value") is not None and not cash.get("pass"):
        flags.append({
            "code": "cash_roi_below_target",
            "severity": "warning",
            "message": f"Cash ROI on money in is {cash['value']}%, below the {cash['target']}% target.",
        })
    bmv = checks.get("bmv")
    if bmv and bmv.get("band") == "abort":
        flags.append({"code": "bmv_abort", "severity": "deal_killer", "message": "Price is more than 25% above sold comparables."})
    elif bmv and bmv.get("band") == "do_not_proceed_at_asking":
        flags.append({"code": "bmv_do_not_proceed", "severity": "warning", "message": "Do not proceed at the asking price. Sold comparables do not support it."})
    elif bmv and bmv.get("band") == "negotiate":
        flags.append({"code": "bmv_negotiate", "severity": "info", "message": "Asking price is above sold comparables. Negotiate before proceeding."})
    lights = checks.get("hmoTrafficLights")
    if lights:
        for key, label in (("noiMargin", "NOI margin"), ("netYield", "net yield"), ("cashOnCash", "cash-on-cash")):
            if lights.get(key) == "red":
                flags.append({"code": f"hmo_{key}_red", "severity": "warning", "message": f"HMO {label} is red."})
    afford = checks.get("affordability")
    if afford and afford.get("icrBindsBelowPlannedLoan"):
        flags.append({
            "code": "icr_binds",
            "severity": "warning",
            "message": "The interest-cover limit is below the planned loan.",
        })
    r2r = checks.get("rentToRent")
    if r2r and not r2r.get("pass"):
        flags.append({"code": "rent_to_rent_fail", "severity": "warning", "message": "Rent-to-rent fails at least one of the profit, margin and payback tests."})
    sa = checks.get("saBreakEven")
    if sa and not sa.get("pass"):
        flags.append({"code": "sa_breakeven_fail", "severity": "warning", "message": "Short-stay income does not cover costs at 50% occupancy."})
    stamp = checks.get("sdlt") or {}
    if stamp.get("needsAdviserCheck"):
        flags.append({"code": "sdlt_adviser", "severity": "info", "message": stamp.get("reason") or "Stamp duty needs an adviser to confirm."})
    refi = checks.get("refinance75")
    if refi and refi.get("pass") is False:
        flags.append({"code": "refinance_75_fail", "severity": "warning", "message": "The 75% refinance does not meet the cash-ROI target on the money left in."})
    for critical in score.get("criticalFlags") or []:
        code = critical.get("type") or "critical"
        severity = "deal_killer" if code in {"article4_hmo", "short_lease", "dev_not_viable"} or (
            code == "negative_cashflow" and float(score.get("total") or 0) <= 55 and "below -£200" in " ".join(score.get("warnings") or [])
        ) else "warning"
        if code == "negative_cashflow" and not any("below -£200" in item or "Monthly cashflow below" in item or "Monthly cash flow below" in item for item in (score.get("warnings") or [])):
            severity = "warning"
        flags.append({"code": code, "severity": severity, "message": critical.get("impact") or critical.get("message") or code})
    return flags


def _checks(data: dict, results: dict, valuation: dict | None) -> dict:
    money_in = results.get("totalCapitalRequired")
    annual = results.get("annualCashFlow")
    checks: dict = {
        "cashRoi": cash_roi(annual, money_in),
        "sdlt": sdlt_check(
            data.get("purchasePrice") or 0,
            data.get("buyerType") or "additional",
            data.get("sdltRateType"),
            data.get("jurisdiction"),
            investment=data.get("investmentType") != "development" or True,
        ),
    }
    # Investment purchases never take first-time-buyer relief. sdlt_check(investment=True) does that.
    market = None
    if valuation and valuation.get("endValue") is not None:
        market = valuation["endValue"]
    elif data.get("arv"):
        market = data["arv"]
    asking = data.get("purchasePrice")
    if market:
        bmv = bmv_check(market, asking)
        if bmv:
            checks["bmv"] = bmv
    kind = data.get("investmentType")
    if kind in {"brr", "flip"} or data.get("arv"):
        refurb = float(data.get("refurbishmentBudget") or 0)
        rate = data.get("refurbContingencyPercent")
        if rate:
            refurb = refurb * (1 + float(rate) / 100)
        refi = refinance75(
            price=float(data.get("purchasePrice") or 0),
            end_value=float(market or data.get("arv") or 0),
            sdlt=results.get("sdltAmount") or 0,
            legals=float(data.get("legalFees") or 0),
            refurb_incl_contingency=refurb,
            other_buying_costs=float(data.get("surveyCosts") or 0) + float(data.get("furnishing") or 0) + float(data.get("otherBuyingCosts") or 0),
            monthly_rent=float(data.get("monthlyRent") or 0) or None,
            interest_rate_pct=float(data.get("interestRate") or 5),
            management_pct=float(data.get("managementFeePercent") or 10),
            maintenance_pct=float(data.get("maintenancePercent") or 10),
        )
        if refi["endValue"]:
            checks["refinance75"] = {key: value for key, value in refi.items() if key != "flipStack" and key != "monthlyProfit"}
            checks["flipStack"] = refi["flipStack"]
    if kind == "hmo":
        revenue = float(results.get("hmoContractRentMonthly") or data.get("monthlyRent") or 0)
        running = float(results.get("monthlyRunningCosts") or 0)
        lights = hmo_traffic_lights(
            revenue_monthly=revenue,
            operating_costs_monthly=running,
            price=float(data.get("purchasePrice") or 0),
            cash_on_cash_pct=results.get("cashOnCashReturn"),
        )
        for extra in ("effectiveAnnualRent", "annualNoi"):
            lights.pop(extra, None)
        checks["hmoTrafficLights"] = lights
        loan = float(data.get("purchasePrice") or 0) * (1 - float(data.get("depositPercentage") or 25) / 100)
        checks["affordability"] = {
            key: value for key, value in affordability(
                rooms=data.get("roomCount"),
                room_rent=data.get("avgRoomRate"),
                apply_hmo_haircut=True,
                tax_band=data.get("taxBand") or "basic",
                price=float(data.get("purchasePrice") or 0),
                planned_loan=loan,
            ).items() if key not in {"plannedLoan", "icrBindsBelowPlannedLoan"} or True
        }
    if kind == "r2r":
        checks["rentToRent"] = {
            key: value for key, value in rent_to_rent(
                revenue=float(data.get("r2rMonthlyRevenue") if data.get("r2rMonthlyRevenue") is not None else data.get("monthlyRent") or 0),
                rent=float(data.get("r2rRent") if data.get("r2rRent") is not None else 0),
                repairs=float(data.get("r2rRepairs") or 0),
                council_tax=float(data.get("r2rCouncilTax") or data.get("councilTax") or 0),
                bills=float(data.get("r2rBills") if data.get("r2rBills") is not None else data.get("bills") or 0),
                internet=float(data.get("r2rInternet") or 0),
                money_in=float(data.get("r2rMoneyIn") or data.get("totalCapitalRequired") or 0),
            ).items() if key != "costs"
        }
    if kind == "r2sa" and data.get("saNightlyRate"):
        cleaning = float(data.get("saCleaningCostPerStay") or 0) * float(data.get("saAvgStaysPerMonth") or 0)
        occupancy = float(data.get("saOccupancyRate") or 0)
        checks["saBreakEven"] = {
            key: value for key, value in sa_break_even(
                nightly_rate=float(data["saNightlyRate"]),
                occupancy_pct=occupancy or 65,
                rent=float(data.get("saMonthlyLease") or 0),
                commission_pct=data.get("saPlatformFeePercent"),
                cleaning_at_base=cleaning,
                utilities_and_council=float(data.get("saUtilitiesMonthly") or 0),
                software=data.get("saChannelManagerMonthly"),
                maintenance_pct=data.get("saMaintenancePercent"),
                base_occupancy_pct=occupancy or 65,
            ).items() if not key.startswith("costs")
        }
    if valuation and valuation.get("compCount") is not None and valuation["compCount"] < 6 and valuation["compCount"] >= 3:
        checks.setdefault("_compNote", valuation["compCount"])
    return checks


def _public_checks(checks: dict) -> dict:
    return {key: value for key, value in checks.items() if not key.startswith("_")}


def analyse(raw_input: dict, backend: dict | None = None, valuation: dict | None = None) -> dict:
    data, assumptions = parse_input(raw_input)
    results = calculate_all(data)
    scoring_input = build_scoring_input(data, results, backend)
    score = score_deal(scoring_input)
    if valuation and valuation.get("confidence"):
        # The modifier expects discountToArvPct and arv. Map the C3 valuation shape.
        mapped = {
            "confidence": valuation.get("confidence"),
            "compCount": valuation.get("compCount"),
            "arv": valuation.get("endValue") if valuation.get("endValue") is not None else valuation.get("arv"),
            "discountToArvPct": valuation.get("bmvPct") if valuation.get("bmvPct") is not None else valuation.get("discountToArvPct"),
        }
        score = apply_comps_modifier(score, mapped)
        score.pop("compsAdjustment", None)
    checks = _public_checks(_checks(data, results, valuation))
    flags = _flags_from_checks(checks, score)
    if "affordability" in checks:
        checks["affordability"] = {
            key: checks["affordability"][key]
            for key in ("acceptedAnnualRent", "icr", "stressRatePct", "maxLoanByIcr", "maxLoanByLtv", "maxLoan", "binding")
            if key in checks["affordability"]
        }
    if valuation and isinstance(valuation.get("compCount"), int) and 0 < valuation["compCount"] < 6:
        flags.append({
            "code": "comps_under_ideal",
            "severity": "info",
            "message": f"{valuation['compCount']} sold comparables is under the ideal 6.",
        })
    return {
        "methodologyVersion": METHODOLOGY_VERSION,
        "engineVersion": ENGINE_VERSION,
        "results": results,
        "score": {key: score[key] for key in ("total", "label", "colour", "categories", "warnings", "criticalFlags")},
        "assumptions": assumptions,
        "checks": checks,
        "flags": flags,
    }


def analyse_hmo_income_case(**kwargs):
    return hmo_income(**kwargs)
