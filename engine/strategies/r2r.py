"""Rent-to-rent screen. Profit, margin and payback use the three methodology tests."""

from __future__ import annotations

from engine.checks import rent_to_rent
from engine.money import r2


def compute_r2r(data: dict) -> dict:
    revenue = float(data.get("r2rMonthlyRevenue") if data.get("r2rMonthlyRevenue") is not None else data.get("monthlyRent") or 0)
    rent = float(data.get("r2rRent") if data.get("r2rRent") is not None else data.get("saMonthlyLease") or 0)
    repairs = float(data.get("r2rRepairs") or 0)
    council = float(data.get("r2rCouncilTax") if data.get("r2rCouncilTax") is not None else data.get("councilTax") or 0)
    bills = float(data.get("r2rBills") if data.get("r2rBills") is not None else data.get("bills") or 0)
    internet = float(data.get("r2rInternet") or 0)
    money_in = float(data.get("r2rMoneyIn") if data.get("r2rMoneyIn") is not None else data.get("totalMoneyIn") or 0)
    check = rent_to_rent(
        revenue=revenue, rent=rent, repairs=repairs, council_tax=council, bills=bills, internet=internet, money_in=money_in,
    )
    annual = r2(check["monthlyProfit"] * 12)
    coc = r2(annual / money_in * 100) if money_in else 0
    return {
        "sdltAmount": 0,
        "sdltBreakdown": [],
        "totalPurchaseCost": 0,
        "totalCapitalRequired": money_in,
        "depositAmount": 0,
        "mortgageAmount": 0,
        "monthlyMortgagePayment": 0,
        "annualMortgageCost": 0,
        "bridgingLoanDetails": None,
        "grossYield": 0,
        "netYield": 0,
        "monthlyIncome": r2(revenue),
        "monthlyExpenses": check["costs"],
        "monthlyCashFlow": check["monthlyProfit"],
        "annualCashFlow": annual,
        "cashOnCashReturn": coc,
        "annualRunningCosts": r2(check["costs"] * 12),
        "monthlyRunningCosts": check["costs"],
        "fiveYearProjection": [],
        "_rentToRent": {key: value for key, value in check.items() if key != "costs"},
    }
