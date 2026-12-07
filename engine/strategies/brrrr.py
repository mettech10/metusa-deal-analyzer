"""BRRRR phase block. Own cash is the unborrowed part of the price, repaid once at refinance."""

from __future__ import annotations

from engine.finance import mortgage_payment
from engine.money import r0, r2
from methodology import load_params


def apply_brrrr(data: dict, *, sdlt_amount: float, mortgage_amount: float, mortgage_type: str) -> dict | None:
    if data.get("investmentType") != "brr" or not data.get("arv") or float(data["arv"]) <= 0:
        return None
    arv = float(data["arv"])
    bridging_loan_amount = 0.0
    if data.get("purchaseType") == "bridging-loan":
        bridging_loan_amount = data["purchasePrice"] * min(max(float(data.get("bridgingLTV") if data.get("bridgingLTV") is not None else 70), 0), 100) / 100
        monthly_rate = max(float(data.get("bridgingMonthlyRate") or 0), 0) / 100
        term = max(float(data.get("bridgingTermMonths") or 0), 0)
        arr = max(float(data.get("bridgingArrangementFee") or 0), 0) / 100
        exit_fee = max(float(data.get("bridgingExitFee") or 0), 0) / 100
        interest = r0(bridging_loan_amount * monthly_rate * term)
        fees = r0(bridging_loan_amount * (arr + exit_fee))
        bridging_total = interest + fees
    else:
        interest = 0
        fees = 0
        bridging_total = 0
    original_payoff = bridging_loan_amount if data.get("purchaseType") == "bridging-loan" else mortgage_amount
    own_cash = data["purchasePrice"] - original_payoff
    acquisition = r0(own_cash + sdlt_amount + data["legalFees"] + data["surveyCosts"])
    defaults = load_params()["defaults"]
    uncertain = bool(data.get("structureUncertain") or data.get("dampUncertain") or data.get("wiringUncertain"))
    fallback = defaults["contingencyUncertainPct"] if uncertain else defaults["contingencyPct"]
    contingency_pct = float(data["refurbContingencyPercent"]) if data.get("refurbContingencyPercent") is not None else fallback
    contingency_pct = min(max(contingency_pct, 0), 50)
    holding_months = min(max(float(data.get("refurbHoldingMonths") or 0), 0), 24)
    holding_each = max(float(data.get("refurbHoldingCostPerMonth") or 0), 0)
    refurb_budget = r0(data.get("refurbishmentBudget") or 0)
    refurb_contingency = r0(refurb_budget * contingency_pct / 100)
    holding_cost = r0(holding_months * holding_each)
    refurb_total = refurb_budget + refurb_contingency + holding_cost
    ltv = min(max(float(data["refinanceLTV"]) if data.get("refinanceLTV") is not None else defaults["refinanceLtvPct"], 0), 100) / 100
    rate = max(float(data["refinanceRate"]) if data.get("refinanceRate") is not None else data["interestRate"], 0)
    term_years = max(float(data["refinanceTermYears"]) if data.get("refinanceTermYears") is not None else 25, 1)
    arr_pct = max(float(data["refinanceArrangementFeePercent"]) if data.get("refinanceArrangementFeePercent") is not None else 1, 0) / 100
    val_fee = max(float(data.get("refinanceValuationFee") or 0), 0)
    new_loan = r0(arv * ltv)
    arrangement = r0(new_loan * arr_pct)
    refinance_fees = arrangement + r0(val_fee)
    monthly = mortgage_payment(new_loan, rate, term_years, mortgage_type)
    invested = r0(acquisition + refurb_total + bridging_total + refinance_fees)
    returned = max(0, new_loan - original_payoff)
    money_left = max(0, invested - returned)
    recycled = r2(returned / invested * 100) if invested else 0
    equity = r0(arv - data["purchasePrice"] - (refurb_budget + refurb_contingency))
    spend = refurb_budget + refurb_contingency
    uplift = r2((arv - data["purchasePrice"]) / spend) if spend else 0
    return {
        "refinancedMortgageAmount": new_loan,
        "moneyLeftInDeal": money_left,
        "equityGained": equity,
        "brrrrEquityAtRefinance": r0(arv - new_loan),
        "brrrrAcquisitionCost": acquisition,
        "brrrrRefurbBudget": refurb_budget,
        "brrrrRefurbContingency": refurb_contingency,
        "brrrrRefurbHoldingCost": holding_cost,
        "brrrrRefurbTotal": refurb_total,
        "brrrrBridgingInterest": interest,
        "brrrrBridgingFees": fees,
        "brrrrBridgingTotal": bridging_total,
        "brrrrRefinanceArrangementFee": arrangement,
        "brrrrRefinanceFees": refinance_fees,
        "brrrrTotalCashInvested": invested,
        "brrrrCapitalReturned": returned,
        "brrrrCapitalRecycledPct": recycled,
        "brrrrRefurbUpliftRatio": uplift,
        "brrrrPostRefinanceRate": rate,
        "finalMonthlyMortgage": monthly,
        "finalAnnualMortgage": monthly * 12,
        "finalMortgageAmount": new_loan,
        "finalTotalCapital": money_left,
        "_contingencyPct": contingency_pct,
    }
