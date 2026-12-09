"""
5-year projection. Pure module: no Flask, no I/O.

Mirror of dealcheck-uk lib/projection.ts (P1-07). Both are checked against
tests/fixtures/projection_golden.json (copied from dealcheck-uk
__tests__/fixtures/projection_golden.json). Keep the formulas identical.

Year n = 1..5, with gR rent growth, gC cost growth, gV capital growth:
    rent_n      = income_1 * (1+gR)^(n-1)            (income_1 already net of voids)
    costs_n     = rent_linked_1 * (1+gR)^(n-1)       (management etc. are % of rent)
                + other_costs_1 * (1+gC)^(n-1)
    mortgage_n  = 12 * monthly payment (constant)
    balance_n   = interest-only: loan
                  repayment: B0(1+i)^(12n) - P((1+i)^(12n) - 1)/i,  i = rate/12
    cashflow_n  = rent_n - costs_n - mortgage_n
    value_n     = value_0 * (1+gV)^n
    equity_n    = value_n - balance_n
    total_return_n = equity_n - capital_invested + sum(cashflow)
    equity_net_n   = value_n * (1 - sale_cost%) - balance_n
"""
from __future__ import annotations

import math

DEFAULT_COST_GROWTH_PCT = 2.5
DEFAULT_SALE_COST_PCT = 3.0
DEFAULT_RENT_GROWTH_PCT = 3.0
DEFAULT_CAPITAL_GROWTH_PCT = 4.0


def js_round(x: float) -> int:
    """JavaScript Math.round: halves round towards +infinity (Python rounds to even)."""
    return int(math.floor(x + 0.5))


def monthly_mortgage_payment(loan: float, annual_rate_pct: float, term_years: float,
                             mortgage_type: str) -> float:
    if loan <= 0 or annual_rate_pct <= 0:
        return 0.0
    i = annual_rate_pct / 100 / 12
    if mortgage_type == 'interest-only':
        return js_round(loan * i * 100) / 100
    n = max(term_years, 1) * 12
    p = (loan * (i * (1 + i) ** n)) / ((1 + i) ** n - 1)
    return js_round(p * 100) / 100


def outstanding_balance(loan: float, annual_rate_pct: float, monthly_payment: float,
                        months: int, mortgage_type: str) -> float:
    if loan <= 0:
        return 0.0
    if mortgage_type == 'interest-only':
        return loan
    i = annual_rate_pct / 100 / 12
    if i <= 0:
        return max(0.0, loan - monthly_payment * months)
    g = (1 + i) ** months
    return max(0.0, loan * g - (monthly_payment * (g - 1)) / i)


def project_years(*, value0, annual_income, rent_linked_costs, other_costs, loan,
                  annual_rate, term_years, mortgage_type, rent_growth_pct,
                  cost_growth_pct, capital_growth_pct, capital_invested,
                  monthly_payment=None, fixed_balance=None,
                  sale_cost_pct=DEFAULT_SALE_COST_PCT, years=5):
    """Return a list of dicts with the same keys as lib/projection.ts ProjectionYear."""
    g_r = rent_growth_pct / 100
    g_c = cost_growth_pct / 100
    g_v = capital_growth_pct / 100
    sale = (DEFAULT_SALE_COST_PCT if sale_cost_pct is None else sale_cost_pct) / 100
    payment = (monthly_payment if monthly_payment is not None
               else monthly_mortgage_payment(loan, annual_rate, term_years, mortgage_type))
    annual_mortgage = js_round(payment * 12 * 100) / 100

    out = []
    cumulative = 0
    for n in range(1, years + 1):
        rent_factor = (1 + g_r) ** (n - 1)
        cost_factor = (1 + g_c) ** (n - 1)
        rent = annual_income * rent_factor
        costs = rent_linked_costs * rent_factor + other_costs * cost_factor
        cashflow = js_round(rent - costs - annual_mortgage)
        cumulative += cashflow
        value = js_round(value0 * (1 + g_v) ** n)
        balance = js_round(
            fixed_balance if fixed_balance is not None
            else outstanding_balance(loan, annual_rate, payment, 12 * n, mortgage_type)
        )
        equity = value - balance
        out.append({
            'year': n,
            'propertyValue': value,
            'equity': equity,
            'annualRent': js_round(rent),
            'annualCashFlow': cashflow,
            'cumulativeCashFlow': cumulative,
            'totalReturn': js_round(equity - capital_invested + cumulative),
            'loanBalance': balance,
            'annualMortgage': js_round(annual_mortgage),
            'annualCosts': js_round(costs),
            'equityNet': js_round(value * (1 - sale) - balance),
        })
    return out
