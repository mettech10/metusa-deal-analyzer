"""Screening checks from methodology 2026.12-v1.

Money is rounded to the penny at the boundary. Percentages are rounded to
two decimal places. Comparisons use the unrounded figure so a value that
displays as 20.00 still passes a 20 target.
"""

from __future__ import annotations

from methodology import load_params
from engine.finance import mortgage_payment
from engine.money import r0, r2
from engine.sdlt import sdlt_check


def _params():
    return load_params()


def _band_three(value: float, green_min: float, amber_min: float) -> str:
    if value >= green_min:
        return "green"
    if value >= amber_min:
        return "amber"
    return "red"


def price_to_comps_band(price_to_comps_pct: float | None) -> str | None:
    if price_to_comps_pct is None:
        return None
    if price_to_comps_pct < 90:
        return "strong"
    if price_to_comps_pct <= 100:
        return "acceptable"
    if price_to_comps_pct <= 110:
        return "negotiate"
    if price_to_comps_pct <= 125:
        return "do_not_proceed_at_asking"
    return "abort"


def cash_roi(annual_cashflow: float | None, money_in: float | None) -> dict:
    target = _params()["targets"]["cashRoiPct"]
    if money_in is None or annual_cashflow is None:
        return {"value": None, "target": target, "pass": False, "basis": "annual_cashflow_over_money_in"}
    if money_in <= 0:
        passed = annual_cashflow > 0
        return {"value": None, "target": target, "pass": passed, "basis": "annual_cashflow_over_money_in"}
    raw = annual_cashflow / money_in * 100
    return {
        "value": r2(raw),
        "target": target,
        "pass": raw >= target - 1e-9,
        "basis": "annual_cashflow_over_money_in",
    }


def bmv_check(market_value: float | None, asking_price: float | None) -> dict | None:
    if not market_value or market_value <= 0 or asking_price is None:
        return None
    bmv_raw = (market_value - asking_price) / market_value * 100
    price_raw = asking_price / market_value * 100
    target = _params()["targets"]["bmvPct"]
    return {
        "marketValue": r0(market_value),
        "bmvPct": r2(bmv_raw),
        "target": target,
        "pass": bmv_raw >= target - 1e-9,
        "priceToCompsPct": r2(price_raw),
        "band": price_to_comps_band(price_raw),
    }


def contingency_amount(works: float, *, uncertain: bool = False) -> dict:
    defaults = _params()["defaults"]
    rate = defaults["contingencyUncertainPct"] if uncertain else defaults["contingencyPct"]
    amount = works * rate / 100
    return {"works": r2(works), "ratePct": rate, "amount": r2(amount), "uncertain": uncertain}


def refinance75(
    *,
    price: float,
    end_value: float,
    sdlt: float = 0,
    legals: float = 0,
    refurb_incl_contingency: float = 0,
    other_buying_costs: float = 0,
    monthly_rent: float | None = None,
    interest_rate_pct: float | None = None,
    management_pct: float | None = None,
    maintenance_pct: float | None = None,
) -> dict:
    defaults = _params()["defaults"]
    target = _params()["targets"]["cashRoiPct"]
    rate = defaults["interestRatePct"] if interest_rate_pct is None else interest_rate_pct
    management = defaults["managementSingleLetPct"] if management_pct is None else management_pct
    maintenance = defaults["maintenanceAndVoidsPct"] if maintenance_pct is None else maintenance_pct
    total = price + sdlt + legals + refurb_incl_contingency + other_buying_costs
    loan = end_value * defaults["refinanceLtvPct"] / 100
    released_raw = loan - total
    money_left_raw = total - loan
    cash_released = released_raw if released_raw > 0 else 0.0
    money_left = money_left_raw if money_left_raw > 0 else 0.0
    roi = None
    infinite = money_left <= 0 and released_raw >= -1e-6
    monthly_profit = None
    if monthly_rent is not None and money_left > 0:
        interest = mortgage_payment(loan, rate, 25, "interest-only")
        costs = interest + monthly_rent * management / 100 + monthly_rent * maintenance / 100
        monthly_profit = monthly_rent - costs
        roi_raw = (monthly_profit * 12) / money_left * 100
        roi = r2(roi_raw)
        passed = roi_raw >= target - 1e-9
    else:
        passed = bool(infinite)
    stack = []
    for pct in _params()["flipStackPctOfEndValue"]:
        stack.append({"pctOfEndValue": pct, "profit": r0(end_value * pct / 100 - total)})
    return {
        "endValue": r0(end_value),
        "loanAt75": r0(loan),
        "totalCost": r0(total),
        "cashReleased": r0(cash_released),
        "moneyLeftIn": r0(money_left),
        "roiOnMoneyLeftIn": roi,
        "roiInfinite": infinite,
        "pass": passed,
        "flipStack": stack,
        "monthlyProfit": None if monthly_profit is None else r2(monthly_profit),
    }


def hmo_traffic_lights(*, revenue_monthly: float, operating_costs_monthly: float, price: float, cash_on_cash_pct: float | None) -> dict:
    lights = _params()["hmoTrafficLights"]
    noi_m = revenue_monthly - operating_costs_monthly
    margin_raw = (noi_m / revenue_monthly * 100) if revenue_monthly else 0.0
    net_yield_raw = (noi_m * 12 / price * 100) if price else 0.0
    coc = cash_on_cash_pct
    coc_band = "red" if coc is None else _band_three(coc, lights["cashOnCashPct"]["greenMin"], lights["cashOnCashPct"]["amberMin"])
    return {
        "noi": r2(noi_m),
        "noiMarginPct": r2(margin_raw),
        "noiMargin": _band_three(margin_raw, lights["noiMarginPct"]["greenMin"], lights["noiMarginPct"]["amberMin"]),
        "netYieldPct": r2(net_yield_raw),
        "netYield": _band_three(net_yield_raw, lights["netYieldPct"]["greenMin"], lights["netYieldPct"]["amberMin"]),
        "cashOnCashPct": None if coc is None else r2(coc),
        "cashOnCash": coc_band,
    }


def hmo_income(*, rooms: float, room_rent: float, occupancy_pct: float, operating_costs_annual: float, price: float) -> dict:
    effective = rooms * room_rent * 12 * occupancy_pct / 100
    noi = effective - operating_costs_annual
    lights = hmo_traffic_lights(
        revenue_monthly=effective / 12,
        operating_costs_monthly=operating_costs_annual / 12,
        price=price,
        cash_on_cash_pct=None,
    )
    # Margin and yield are on the annual occupancy-adjusted income.
    margin_raw = (noi / effective * 100) if effective else 0.0
    yield_raw = (noi / price * 100) if price else 0.0
    spec = _params()["hmoTrafficLights"]
    lights["noi"] = r2(noi / 12)
    lights["noiMarginPct"] = r2(margin_raw)
    lights["noiMargin"] = _band_three(margin_raw, spec["noiMarginPct"]["greenMin"], spec["noiMarginPct"]["amberMin"])
    lights["netYieldPct"] = r2(yield_raw)
    lights["netYield"] = _band_three(yield_raw, spec["netYieldPct"]["greenMin"], spec["netYieldPct"]["amberMin"])
    lights["effectiveAnnualRent"] = r0(effective)
    lights["annualNoi"] = r0(noi)
    return lights


def affordability(
    *,
    accepted_annual_rent: float | None = None,
    rooms: float | None = None,
    room_rent: float | None = None,
    apply_hmo_haircut: bool = False,
    tax_band: str = "basic",
    price: float,
    ltv_pct: float | None = None,
    planned_loan: float | None = None,
) -> dict:
    spec = _params()["affordability"]
    defaults = _params()["defaults"]
    ltv = defaults["ltvPct"] if ltv_pct is None else ltv_pct
    if accepted_annual_rent is None:
        gross = (rooms or 0) * (room_rent or 0) * 12
        if apply_hmo_haircut:
            gross = gross * (1 - spec["hmoRoomRentHaircutPct"] / 100)
        accepted = gross
    else:
        accepted = accepted_annual_rent
    higher = str(tax_band).lower() in {"higher", "additional", "higher-rate"}
    icr_pct = spec["icrHigherRatePct"] if higher else spec["icrBasicOrCompanyPct"]
    icr = icr_pct / 100
    stress = spec["stressRatePct"] / 100
    max_icr = accepted / icr / stress if icr and stress else 0.0
    max_ltv = price * ltv / 100
    binding = "ltv" if max_ltv <= max_icr else "icr"
    maximum = min(max_icr, max_ltv)
    return {
        "acceptedAnnualRent": r0(accepted),
        "icr": icr,
        "stressRatePct": spec["stressRatePct"],
        "maxLoanByIcr": r0(max_icr),
        "maxLoanByLtv": r0(max_ltv),
        "maxLoan": r0(maximum),
        "binding": binding,
        "plannedLoan": None if planned_loan is None else r0(planned_loan),
        "icrBindsBelowPlannedLoan": planned_loan is not None and max_icr + 0.5 < planned_loan,
    }


def rent_to_rent(*, revenue: float, rent: float, repairs: float, council_tax: float, bills: float, internet: float, money_in: float) -> dict:
    spec = _params()["rentToRent"]
    costs = rent + repairs + council_tax + bills + internet
    profit = revenue - costs
    margin = (profit / revenue * 100) if revenue else 0.0
    payback = (money_in / profit) if profit > 0 else None
    tests = {
        "profit500": profit + 1e-9 >= spec["minMonthlyProfit"],
        "margin20": margin + 1e-9 >= spec["minMarginPct"],
        "payback6": payback is not None and payback <= spec["maxPaybackMonths"] + 1e-9,
    }
    return {
        "monthlyProfit": r2(profit),
        "marginPct": r2(margin),
        "paybackMonths": None if payback is None else round(payback + 1e-12, 1),
        "costs": r2(costs),
        "tests": tests,
        "pass": all(tests.values()),
    }


def sa_break_even(
    *,
    nightly_rate: float,
    occupancy_pct: float,
    rent: float,
    commission_pct: float | None = None,
    cleaning_at_base: float,
    utilities_and_council: float,
    software: float | None = None,
    maintenance_pct: float | None = None,
    base_occupancy_pct: float | None = None,
) -> dict:
    spec = _params()["shortStay"]
    defaults = _params()["defaults"]
    commission = defaults["shortStayCommissionPct"] if commission_pct is None else commission_pct
    software_cost = defaults["channelManagerMonthly"] if software is None else software
    maint_pct = spec["maintenancePctOfTurnover"] if maintenance_pct is None else maintenance_pct
    base = occupancy_pct if base_occupancy_pct is None else base_occupancy_pct

    def _at(occ: float, *, scale_cleaning: bool) -> tuple[float, float, float]:
        turnover = nightly_rate * (occ / 100) * 30
        cleaning = cleaning_at_base * (occ / base) if scale_cleaning and base else cleaning_at_base
        costs = (
            rent
            + turnover * commission / 100
            + cleaning
            + utilities_and_council
            + software_cost
            + turnover * maint_pct / 100
        )
        return turnover, costs, turnover - costs

    turnover, costs, profit = _at(occupancy_pct, scale_cleaning=False)
    low_occ = spec["breakEvenOccupancyPct"]
    turnover_50, costs_50, profit_50 = _at(low_occ, scale_cleaning=True)
    return {
        "turnoverAtTarget": r2(turnover),
        "profitAtTarget": r2(profit),
        "costsAtTarget": r2(costs),
        "turnoverAt50": r2(turnover_50),
        "costsAt50": r2(costs_50),
        "profitAt50": r2(profit_50),
        "pass": profit_50 >= -1e-6,
    }


def single_let_screen(data: dict) -> dict:
    """Worked single-let screen used by the golden case and by analyse."""
    price = float(data["purchasePrice"])
    rent = float(data["monthlyRent"])
    deposit_pct = float(data["depositPercentage"])
    rate = float(data["interestRate"])
    legal = float(data["legalFees"])
    survey = float(data.get("surveyCosts") or 0)
    refurb = float(data.get("refurbishmentBudget") or 0)
    furnishing = float(data.get("furnishing") or 0)
    other = float(data.get("otherBuyingCosts") or 0)
    insurance_annual = float(data.get("insurance") or 0)
    management_pct = float(data["managementFeePercent"])
    maintenance_pct = float(data["maintenancePercent"])
    void_weeks = float(data.get("voidWeeks") or 0)
    loan = price * (1 - deposit_pct / 100) if data.get("purchaseType") != "cash" else 0
    if data.get("purchaseType") == "cash":
        deposit = price
    else:
        deposit = price * deposit_pct / 100
    interest = mortgage_payment(loan, rate, float(data.get("mortgageTerm") or 25), data.get("mortgageType") or "interest-only")
    stamp = sdlt_check(
        price,
        data.get("buyerType") or "additional",
        data.get("sdltRateType"),
        data.get("jurisdiction"),
        investment=True,
    )
    contract = rent * 12
    collected = contract * ((52 - void_weeks) / 52)
    management = rent * management_pct / 100
    maintenance = contract * maintenance_pct / 100 / 12
    insurance = insurance_annual / 12
    bills = float(data.get("bills") or 0) + float(data.get("councilTax") or 0)
    monthly_costs = interest + management + maintenance + insurance + bills
    monthly_income = collected / 12
    cashflow = monthly_income - monthly_costs
    money_in = deposit + stamp["amount"] + legal + survey + refurb + furnishing + other
    running = (management + maintenance + insurance + bills) * 12
    return {
        "interestMonthly": r2(interest),
        "cashflowMonthly": r2(cashflow),
        "cashflowAnnual": r2(cashflow * 12),
        "sdlt": stamp["amount"],
        "moneyIn": r0(money_in),
        "loan": r0(loan),
        "deposit": r0(deposit),
        "contractAnnualRent": r0(contract),
        "collectedAnnualRent": collected,
        "monthlyIncome": monthly_income,
        "monthlyRunning": management + maintenance + insurance + bills,
        "annualRunning": running,
        "stamp": stamp,
        "cashRoi": cash_roi(cashflow * 12, money_in),
    }
