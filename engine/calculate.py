"""calculate_all: port of the frontend calculateAll, with methodology defaults applied by the parser."""

from __future__ import annotations

from engine.finance import bridging_loan, mortgage_payment
from engine.money import r0, r2
from engine.sdlt import calculate_investment_sdlt
from engine.strategies.brrrr import apply_brrrr
from engine.strategies.btl import running_costs
from engine.strategies.development import calculate_development
from engine.strategies.flip import compute_flip
from engine.strategies.hmo import hmo_fields
from engine.strategies.r2r import compute_r2r
from engine.strategies.sa import compute_sa


def _projection(price, annual_rent, annual_cashflow, mortgage, growth, rent_growth):
    rows = []
    cumulative = 0.0
    for year in range(1, 6):
        property_value = r0(price * (1 + growth / 100) ** year)
        equity = property_value - mortgage
        projected_rent = r0(annual_rent * (1 + rent_growth / 100) ** year)
        projected_cf = r0(annual_cashflow * (1 + rent_growth / 100) ** year)
        cumulative += projected_cf
        rows.append({
            "year": year,
            "propertyValue": property_value,
            "equity": equity,
            "annualRent": projected_rent,
            "annualCashFlow": projected_cf,
            "cumulativeCashFlow": cumulative,
            "totalReturn": equity - (price - mortgage) + cumulative,
        })
    return rows


def _drop_private(result: dict) -> dict:
    return {key: value for key, value in result.items() if not key.startswith("_") and value is not None}


def calculate_all(data: dict) -> dict:
    kind = data.get("investmentType")
    if kind == "development":
        dev = calculate_development(data)
        stamp = calculate_investment_sdlt(data["purchasePrice"], data.get("buyerType") or "additional", data.get("sdltRateType") or "residential")
        return {
            "sdltAmount": stamp["total"],
            "sdltBreakdown": stamp["breakdown"],
            "totalPurchaseCost": dev["totalDevelopmentCost"],
            "totalCapitalRequired": dev["equityRequired"],
            "depositAmount": dev["equityRequired"],
            "mortgageAmount": dev["financeFacilityLoan"],
            "monthlyMortgagePayment": 0,
            "annualMortgageCost": 0,
            "grossYield": 0,
            "netYield": 0,
            "monthlyIncome": 0,
            "monthlyExpenses": 0,
            "monthlyCashFlow": 0,
            "annualCashFlow": 0,
            "cashOnCashReturn": dev["roe"],
            "annualRunningCosts": 0,
            "monthlyRunningCosts": 0,
            "development": dev,
            "fiveYearProjection": [],
        }
    if kind == "r2sa":
        return _drop_private(compute_sa(data))
    if kind == "r2r":
        return _drop_private(compute_r2r(data))
    if kind == "flip":
        return _drop_private(compute_flip(data))

    stamp = calculate_investment_sdlt(data["purchasePrice"], data.get("buyerType") or "additional", data.get("sdltRateType"))
    sdlt_amount = stamp["total"]
    if data.get("purchaseType") == "cash":
        deposit = data["purchasePrice"]
        loan = 0
    else:
        deposit = r0(data["purchasePrice"] * data["depositPercentage"] / 100)
        loan = data["purchasePrice"] - deposit
    furnishing = float(data.get("furnishing") or 0)
    other = float(data.get("otherBuyingCosts") or 0)
    purchase_cost = data["purchasePrice"] + sdlt_amount + data["legalFees"] + data["surveyCosts"] + data["refurbishmentBudget"] + furnishing + other
    capital = deposit + sdlt_amount + data["legalFees"] + data["surveyCosts"] + data["refurbishmentBudget"] + furnishing + other

    monthly_mortgage = 0.0
    bridging = None
    if data.get("purchaseType") == "bridging-loan":
        result = bridging_loan(
            loan,
            float(data.get("bridgingMonthlyRate") or 0.75),
            float(data.get("bridgingTermMonths") or 12),
            float(data.get("bridgingArrangementFee") or 1),
            float(data.get("bridgingExitFee") or 0.5),
        )
        bridging = {
            "loanAmount": loan,
            "monthlyInterestRate": float(data.get("bridgingMonthlyRate") or 0.75),
            "termMonths": float(data.get("bridgingTermMonths") or 12),
            **result,
        }
    elif data.get("purchaseType") != "cash":
        monthly_mortgage = mortgage_payment(loan, data["interestRate"], data["mortgageTerm"], data["mortgageType"])

    is_brr = kind == "brr"
    exit_strategy = (data.get("brrrExitStrategy") or "btl") if is_brr else "btl"
    is_hmo = kind == "hmo" or (is_brr and exit_strategy == "hmo")
    is_brr_sa = is_brr and exit_strategy == "sa"
    derived = float(data.get("saNightlyRate") or 0) * (float(data.get("saOccupancyRate") or 0) / 100) * 30
    explicit = float(data.get("saMonthlySARevenue") or 0)
    sa_revenue = explicit if explicit > 0 else derived
    void_weeks = float(data["hmoRoomVoidWeeks"]) if is_hmo and data.get("hmoRoomVoidWeeks") is not None else float(data.get("voidWeeks") or 0)
    effective_weeks = 52 - void_weeks
    contract_annual = r0(sa_revenue * 12) if is_brr_sa else float(data.get("monthlyRent") or 0) * 12
    annual_rent = contract_annual if is_brr_sa else r0(contract_annual * (effective_weeks / 52))
    monthly_income = r2(sa_revenue) if is_brr_sa else r2(annual_rent / 12)

    sa_op = r2(
        sa_revenue * (float(data["saPlatformFeePercent"]) if data.get("saPlatformFeePercent") is not None else 15) / 100
        + (float(data["saCleaningCostPerStay"]) if data.get("saCleaningCostPerStay") is not None else 80)
        * (float(data["saAvgStaysPerMonth"]) if data.get("saAvgStaysPerMonth") is not None else 8)
        + (float(data["saUtilitiesMonthly"]) if data.get("saUtilitiesMonthly") is not None else 200)
        + (float(data["saInsuranceAnnual"]) if data.get("saInsuranceAnnual") is not None else 800) / 12
        + sa_revenue * (float(data["saManagementFeePercent"]) if data.get("saManagementFeePercent") is not None else 20) / 100
        + sa_revenue * (float(data["saMaintenancePercent"]) if data.get("saMaintenancePercent") is not None else 5) / 100
    ) if is_brr_sa else 0
    costs = running_costs(data, contract_annual=contract_annual, is_hmo=is_hmo, sa_monthly_op=sa_op, is_brr_sa=is_brr_sa)

    final_mortgage_amount = loan
    final_monthly = monthly_mortgage
    final_annual_mortgage = monthly_mortgage * 12
    final_capital = capital
    brrr = apply_brrrr(data, sdlt_amount=sdlt_amount, mortgage_amount=loan, mortgage_type=data["mortgageType"])
    extra = {}
    if brrr:
        final_monthly = brrr.pop("finalMonthlyMortgage")
        final_annual_mortgage = brrr.pop("finalAnnualMortgage")
        final_mortgage_amount = brrr.pop("finalMortgageAmount")
        final_capital = brrr.pop("finalTotalCapital")
        brrr.pop("_contingencyPct", None)
        extra = brrr

    monthly_expenses = r2(final_monthly + costs["monthlyRunningCosts"])
    monthly_cashflow = r2(monthly_income - monthly_expenses)
    annual_cashflow = r2(monthly_cashflow * 12)
    coc = r2(annual_cashflow / final_capital * 100) if final_capital else 0
    gross = r2(contract_annual / data["purchasePrice"] * 100) if data["purchasePrice"] else 0
    net = r2((annual_rent - costs["annualRunningCosts"]) / data["purchasePrice"] * 100) if data["purchasePrice"] else 0
    after = r2((annual_rent - costs["annualRunningCosts"] - final_annual_mortgage) / data["purchasePrice"] * 100) if data["purchasePrice"] else 0
    growth = min(max(float(data["capitalGrowthRate"]) if data.get("capitalGrowthRate") is not None else 4, 0), 30)
    base_value = arv if (is_brr and (arv := float(data.get("arv") or 0))) else data["purchasePrice"]
    projection = _projection(base_value, annual_rent, annual_cashflow, final_mortgage_amount, growth, float(data.get("annualRentIncrease") or 0))
    hmo = hmo_fields(
        data,
        monthly_income=monthly_income,
        effective_weeks=effective_weeks,
        licence_annual=costs["hmoLicenceAnnual"],
        term_years=costs["hmoLicenceTermYears"],
    ) if is_hmo else {}

    result = {
        "sdltAmount": sdlt_amount,
        "sdltBreakdown": stamp["breakdown"],
        "totalPurchaseCost": purchase_cost,
        "totalCapitalRequired": final_capital,
        "depositAmount": deposit,
        "mortgageAmount": final_mortgage_amount,
        "monthlyMortgagePayment": final_monthly,
        "annualMortgageCost": final_annual_mortgage,
        "bridgingLoanDetails": bridging,
        "grossYield": gross,
        "netYield": net,
        "yieldAfterFinance": after,
        "monthlyIncome": monthly_income,
        "monthlyExpenses": monthly_expenses,
        "monthlyCashFlow": monthly_cashflow,
        "annualCashFlow": annual_cashflow,
        "cashOnCashReturn": coc,
        "annualRunningCosts": costs["annualRunningCosts"],
        "monthlyRunningCosts": costs["monthlyRunningCosts"],
        "fiveYearProjection": projection,
        **extra,
        **hmo,
    }
    return _drop_private(result)
