"""Mortgage and bridging, ported from the frontend finance helpers."""

from __future__ import annotations

import math

from engine.money import r0, r2


def mortgage_payment(principal: float, annual_rate: float, term_years: float, mortgage_type: str) -> float:
    if principal <= 0 or annual_rate <= 0:
        return 0.0
    monthly_rate = annual_rate / 100 / 12
    if mortgage_type == "interest-only":
        return r2(principal * monthly_rate)
    periods = term_years * 12
    if periods <= 0 or monthly_rate <= 0:
        return 0.0
    payment = (principal * (monthly_rate * math.pow(1 + monthly_rate, periods))) / (
        math.pow(1 + monthly_rate, periods) - 1
    )
    return r2(payment)


def bridging_loan(
    loan_amount: float,
    monthly_rate: float,
    term_months: float,
    arrangement_fee_percent: float = 1,
    exit_fee_percent: float = 0.5,
) -> dict:
    if loan_amount <= 0 or monthly_rate <= 0:
        return {
            "monthlyInterest": 0.0,
            "totalInterest": 0.0,
            "arrangementFee": 0,
            "exitFee": 0,
            "totalCost": 0,
            "totalRepayment": 0,
            "apr": 0.0,
        }
    monthly_interest = r2(loan_amount * (monthly_rate / 100))
    total_interest = r2(monthly_interest * term_months)
    arrangement = r0(loan_amount * (arrangement_fee_percent / 100))
    exit_fee = r0(loan_amount * (exit_fee_percent / 100))
    total_cost = total_interest + arrangement + exit_fee
    total_repayment = loan_amount + total_interest + exit_fee
    effective_annual = (math.pow(1 + monthly_rate / 100, 12) - 1) * 100
    fee_drag = (arrangement_fee_percent + exit_fee_percent) / max(term_months / 12, 0.083)
    return {
        "monthlyInterest": monthly_interest,
        "totalInterest": total_interest,
        "arrangementFee": arrangement,
        "exitFee": exit_fee,
        "totalCost": total_cost,
        "totalRepayment": total_repayment,
        "apr": r2(effective_annual + fee_drag),
    }
