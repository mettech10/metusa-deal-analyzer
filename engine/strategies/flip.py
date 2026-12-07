"""Flip branch. Contingency defaults to the methodology 20% (25% when uncertain)."""

from __future__ import annotations

from engine.finance import bridging_loan, mortgage_payment
from engine.money import r0, r2
from engine.sdlt import calculate_investment_sdlt
from methodology import load_params


def _flip_score(pre_tax: float, post_tax_roi: float, arv: float, price: float, simple: bool, strict: bool, refurb: float, months: float) -> dict:
    margin = (pre_tax / arv * 100) if arv else 0
    if margin >= 25:
        margin_score = 25
    elif margin >= 20:
        margin_score = r0(18 + ((margin - 20) / 5) * 7)
    elif margin >= 15:
        margin_score = r0(12 + ((margin - 15) / 5) * 6)
    elif margin >= 10:
        margin_score = r0(6 + ((margin - 10) / 5) * 6)
    elif margin >= 5:
        margin_score = r0(2 + ((margin - 5) / 5) * 4)
    elif margin >= 0:
        margin_score = r0((margin / 5) * 2)
    else:
        margin_score = 0
    roi = post_tax_roi
    if roi >= 30:
        roi_score = 25
    elif roi >= 20:
        roi_score = r0(18 + ((roi - 20) / 10) * 7)
    elif roi >= 15:
        roi_score = r0(12 + ((roi - 15) / 5) * 6)
    elif roi >= 10:
        roi_score = r0(6 + ((roi - 10) / 5) * 6)
    elif roi >= 5:
        roi_score = r0(2 + ((roi - 5) / 5) * 4)
    elif roi >= 0:
        roi_score = r0((roi / 5) * 2)
    else:
        roi_score = 0
    seventy = 20 if strict else 10 if simple else 0
    uplift = ((arv - price) / refurb) if refurb else 0
    if uplift >= 2.5:
        uplift_score = 15
    elif uplift >= 1.5:
        uplift_score = r0(9 + ((uplift - 1.5) / 1.0) * 6)
    elif uplift >= 1.0:
        uplift_score = r0(4 + ((uplift - 1.0) / 0.5) * 5)
    elif uplift >= 0.5:
        uplift_score = r0(1 + ((uplift - 0.5) / 0.5) * 3)
    else:
        uplift_score = 0
    if months <= 4:
        time_score = 15
    elif months <= 6:
        time_score = r0(12 + ((6 - months) / 2) * 3)
    elif months <= 9:
        time_score = r0(8 + ((9 - months) / 3) * 4)
    elif months <= 12:
        time_score = r0(4 + ((12 - months) / 3) * 4)
    elif months <= 18:
        time_score = r0(1 + ((18 - months) / 6) * 3)
    else:
        time_score = 0
    total = max(0, min(100, margin_score + roi_score + seventy + uplift_score + time_score))
    if total >= 85:
        label = "Excellent"
    elif total >= 70:
        label = "Strong"
    elif total >= 50:
        label = "Decent"
    elif total >= 30:
        label = "Marginal"
    else:
        label = "Poor"
    return {"total": total, "label": label}


def compute_flip(data: dict) -> dict:
    arv = float(data.get("arv") or data["purchasePrice"])
    stamp = calculate_investment_sdlt(data["purchasePrice"], data.get("buyerType") or "additional", data.get("sdltRateType"))
    sdlt_amount = stamp["total"]
    acquisition = r0(data["purchasePrice"] + sdlt_amount + data["legalFees"] + data["surveyCosts"])
    defaults = load_params()["defaults"]
    uncertain = bool(data.get("structureUncertain") or data.get("dampUncertain") or data.get("wiringUncertain"))
    fallback = defaults["contingencyUncertainPct"] if uncertain else defaults["contingencyPct"]
    contingency_pct = data["refurbContingencyPercent"] if data.get("refurbContingencyPercent") is not None else fallback
    contingency_pct = min(max(float(contingency_pct), 0), 50)
    refurb_budget = r0(data.get("refurbishmentBudget") or 0)
    refurb_contingency = r0(refurb_budget * (contingency_pct / 100))
    refurb_total = refurb_budget + refurb_contingency
    months = min(max(float(data.get("flipHoldingMonths") if data.get("flipHoldingMonths") is not None else 6), 0), 36)
    monthly_holding = r0(
        float(data.get("flipCouncilTaxMonthly") or 0)
        + float(data.get("flipInsuranceMonthly") or 0)
        + float(data.get("flipUtilitiesMonthly") or 0)
        + float(data.get("flipServiceChargeMonthly") or 0)
    )
    holding_total = r0(monthly_holding * months)
    finance_total = 0
    bridging = None
    if data.get("purchaseType") == "cash":
        deposit = data["purchasePrice"]
        loan = 0
    else:
        deposit = r0(data["purchasePrice"] * (data["depositPercentage"] / 100))
        loan = data["purchasePrice"] - deposit
    if data.get("purchaseType") == "bridging-loan":
        result = bridging_loan(
            loan,
            float(data.get("bridgingMonthlyRate") or 0.75),
            months or float(data.get("bridgingTermMonths") or 12),
            float(data.get("bridgingArrangementFee") or 1),
            float(data.get("bridgingExitFee") or 0.5),
        )
        finance_total = result["totalCost"]
        bridging = {
            "loanAmount": loan,
            "monthlyInterestRate": float(data.get("bridgingMonthlyRate") or 0.75),
            "termMonths": months or float(data.get("bridgingTermMonths") or 12),
            **result,
        }
    elif data.get("purchaseType") == "mortgage":
        monthly = mortgage_payment(loan, data["interestRate"], data["mortgageTerm"], data["mortgageType"])
        finance_total = r0(monthly * months)
    agent_pct = max(float(data["flipAgentFeePercent"]) if data.get("flipAgentFeePercent") is not None else 1.5, 0)
    agent_fee = r0(arv * agent_pct / 100)
    sale_legal = max(float(data["flipSaleLegalFees"]) if data.get("flipSaleLegalFees") is not None else 1500, 0)
    marketing = max(float(data["flipMarketingCosts"]) if data.get("flipMarketingCosts") is not None else 500, 0)
    exit_total = agent_fee + sale_legal + marketing
    gross = arv - data["purchasePrice"] - refurb_budget
    pre_tax = r0(arv - acquisition - refurb_total - holding_total - finance_total - exit_total)
    ownership = data.get("flipOwnershipStructure") or "individual"
    if ownership == "limited-company":
        tax_type = "ct"
        ct_rate = min(max(float(data["flipCorporationTaxRate"]) if data.get("flipCorporationTaxRate") is not None else 25, 0), 40)
        taxable = max(0, pre_tax)
        tax = r0(taxable * ct_rate / 100)
        rate_used = ct_rate
    else:
        tax_type = "cgt"
        cost_base = data["purchasePrice"] + sdlt_amount + data["legalFees"] + data["surveyCosts"] + refurb_total + exit_total
        raw_gain = max(0, arv - cost_base)
        allowance = min(max(float(data["flipCGTAllowanceRemaining"]) if data.get("flipCGTAllowanceRemaining") is not None else 3000, 0), 3000)
        other_gains = max(float(data.get("flipOtherGainsThisYear") or 0), 0)
        taxable = r0(max(0, raw_gain - max(0, allowance - other_gains)))
        rate_used = 18 if data.get("flipTaxBand") == "basic" else 24
        tax = r0(taxable * rate_used / 100)
    post_tax = pre_tax - tax
    capital = r0(deposit + sdlt_amount + data["legalFees"] + data["surveyCosts"] + refurb_total + holding_total + finance_total + exit_total)
    post_roi = r2(post_tax / capital * 100) if capital else 0
    pre_roi = r2(pre_tax / capital * 100) if capital else 0
    simple_mao = r0(arv * 0.7 - refurb_total)
    non_purchase = sdlt_amount + data["legalFees"] + data["surveyCosts"] + refurb_total + holding_total + finance_total + exit_total
    strict_mao = r0(arv * 0.7 - non_purchase)
    simple_pass = data["purchasePrice"] <= simple_mao
    strict_pass = data["purchasePrice"] <= strict_mao
    percent = r2(data["purchasePrice"] / arv * 100) if arv else 0
    score = _flip_score(pre_tax, post_roi, arv, data["purchasePrice"], simple_pass, strict_pass, refurb_budget, months)
    return {
        "sdltAmount": sdlt_amount,
        "sdltBreakdown": stamp["breakdown"],
        "totalPurchaseCost": acquisition + refurb_budget,
        "totalCapitalRequired": capital,
        "depositAmount": deposit,
        "mortgageAmount": loan,
        "monthlyMortgagePayment": 0,
        "annualMortgageCost": 0,
        "bridgingLoanDetails": bridging,
        "grossYield": 0,
        "netYield": 0,
        "monthlyIncome": 0,
        "monthlyExpenses": 0,
        "monthlyCashFlow": 0,
        "annualCashFlow": post_tax,
        "cashOnCashReturn": post_roi,
        "annualRunningCosts": 0,
        "monthlyRunningCosts": 0,
        "flipGrossProfit": gross,
        "flipSellingCosts": exit_total,
        "flipFinanceCosts": finance_total,
        "flipNetProfit": pre_tax,
        "flipROI": pre_roi,
        "flipAcquisitionCost": acquisition,
        "flipRefurbBudget": refurb_budget,
        "flipRefurbContingency": refurb_contingency,
        "flipRefurbTotal": refurb_total,
        "flipHoldingMonths": months,
        "flipMonthlyHoldingCost": monthly_holding,
        "flipHoldingCostsTotal": holding_total,
        "flipAgentFee": agent_fee,
        "flipMarketingCosts": marketing,
        "flipExitCostsTotal": exit_total,
        "flipFinanceTotal": finance_total,
        "flipPreTaxProfit": pre_tax,
        "flipTaxType": tax_type,
        "flipTaxableGain": taxable,
        "flipTaxLiability": tax,
        "flipTaxRateUsed": rate_used,
        "flipPostTaxProfit": post_tax,
        "flipPostTaxROI": post_roi,
        "flipTotalCapitalInvested": capital,
        "flipSimpleMAO": simple_mao,
        "flipStrictMAO": strict_mao,
        "flipPassesSimple70": simple_pass,
        "flipPassesStrict70": strict_pass,
        "flipPercentOfARV": percent,
        "flipTotalProjectMonths": months,
        "flipDealScore": score["total"],
        "flipDealScoreLabel": score["label"],
        "fiveYearProjection": [],
        "_contingencyPct": contingency_pct,
        "_arv": arv,
    }
