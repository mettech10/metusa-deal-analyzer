"""Serviced accommodation branch, ported from the frontend SA path."""

from __future__ import annotations

from engine.finance import mortgage_payment
from engine.money import r0, r2
from engine.sdlt import calculate_investment_sdlt


def _projection(price, annual_rent, annual_cashflow, mortgage, growth, rent_growth):
    rows = []
    cumulative = 0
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


def compute_sa(data: dict) -> dict:
    owned = data.get("saOwnershipType") == "own"
    derived = float(data.get("saNightlyRate") or 0) * (float(data.get("saOccupancyRate") or 0) / 100) * 30
    explicit = float(data.get("saMonthlySARevenue") or 0)
    revenue = explicit if explicit > 0 else derived
    platform = revenue * (float(data["saPlatformFeePercent"]) if data.get("saPlatformFeePercent") is not None else 15) / 100
    cleaning = (float(data["saCleaningCostPerStay"]) if data.get("saCleaningCostPerStay") is not None else 80) * (
        float(data["saAvgStaysPerMonth"]) if data.get("saAvgStaysPerMonth") is not None else 8
    )
    utilities = float(data["saUtilitiesMonthly"]) if data.get("saUtilitiesMonthly") is not None else 200
    insurance_annual = float(data["saInsuranceAnnual"]) if data.get("saInsuranceAnnual") is not None else 800
    insurance = insurance_annual / 12
    management = revenue * (float(data["saManagementFeePercent"]) if data.get("saManagementFeePercent") is not None else 20) / 100
    maintenance = revenue * (float(data["saMaintenancePercent"]) if data.get("saMaintenancePercent") is not None else 5) / 100
    channel = float(data["saChannelManagerMonthly"]) if data.get("saChannelManagerMonthly") is not None else 0
    op = r2(platform + cleaning + utilities + insurance + management + maintenance + channel)
    if not owned:
        rent_paid = float(data.get("saMonthlyLease") or data.get("monthlyRent") or 0)
        furniture = float(data.get("saSetupCosts") or 0)
        cleaning_per = float(data["saCleaningCostPerStay"]) if data.get("saCleaningCostPerStay") is not None else 80
        capital = r0(rent_paid * 2 + rent_paid + utilities * 2 + insurance_annual + cleaning_per * 3 + furniture)
        expenses = r2(rent_paid + op)
        cashflow = r2(revenue - expenses)
        annual = r2(cashflow * 12)
        coc = r2(annual / capital * 100) if capital else 0
        return {
            "sdltAmount": 0,
            "sdltBreakdown": [],
            "totalPurchaseCost": 0,
            "totalCapitalRequired": capital,
            "depositAmount": 0,
            "mortgageAmount": 0,
            "monthlyMortgagePayment": 0,
            "annualMortgageCost": 0,
            "bridgingLoanDetails": None,
            "grossYield": 0,
            "netYield": 0,
            "monthlyIncome": r2(revenue),
            "monthlyExpenses": expenses,
            "monthlyCashFlow": cashflow,
            "annualCashFlow": annual,
            "cashOnCashReturn": coc,
            "annualRunningCosts": r2(expenses * 12),
            "monthlyRunningCosts": expenses,
            "fiveYearProjection": [],
        }
    stamp = calculate_investment_sdlt(data["purchasePrice"], data.get("buyerType") or "additional", data.get("sdltRateType"))
    if data.get("purchaseType") == "cash":
        deposit = data["purchasePrice"]
        loan = 0
        monthly_mortgage = 0
    else:
        deposit = r0(data["purchasePrice"] * data["depositPercentage"] / 100)
        loan = data["purchasePrice"] - deposit
        monthly_mortgage = mortgage_payment(loan, data["interestRate"], data["mortgageTerm"], data["mortgageType"])
    setup = float(data.get("saSetupCosts") or 5000)
    capital = deposit + stamp["total"] + data["legalFees"] + data["surveyCosts"] + data["refurbishmentBudget"] + setup
    purchase_cost = data["purchasePrice"] + stamp["total"] + data["legalFees"] + data["surveyCosts"] + data["refurbishmentBudget"] + setup
    expenses = r2(monthly_mortgage + op)
    cashflow = r2(revenue - expenses)
    annual = r2(cashflow * 12)
    annual_revenue = revenue * 12
    price = data["purchasePrice"]
    gross = r2(annual_revenue / price * 100) if price else 0
    net = r2((annual_revenue - op * 12) / price * 100) if price else 0
    after = r2((annual_revenue - expenses * 12) / price * 100) if price else 0
    coc = r2(annual / capital * 100) if capital else 0
    growth = min(max(float(data["capitalGrowthRate"]) if data.get("capitalGrowthRate") is not None else 4, 0), 30)
    return {
        "sdltAmount": stamp["total"],
        "sdltBreakdown": stamp["breakdown"],
        "totalPurchaseCost": purchase_cost,
        "totalCapitalRequired": capital,
        "depositAmount": deposit,
        "mortgageAmount": loan,
        "monthlyMortgagePayment": monthly_mortgage,
        "annualMortgageCost": monthly_mortgage * 12,
        "bridgingLoanDetails": None,
        "grossYield": gross,
        "netYield": net,
        "yieldAfterFinance": after,
        "monthlyIncome": r2(revenue),
        "monthlyExpenses": expenses,
        "monthlyCashFlow": cashflow,
        "annualCashFlow": annual,
        "cashOnCashReturn": coc,
        "annualRunningCosts": r2(op * 12),
        "monthlyRunningCosts": op,
        "fiveYearProjection": _projection(price, annual_revenue, annual, loan, growth, 2),
    }
