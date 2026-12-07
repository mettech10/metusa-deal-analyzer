"""Property development appraisal, ported from the frontend development engine."""

from __future__ import annotations

import math

from engine.money import r0, r2
from engine.sdlt import calculate_investment_sdlt


def _n(data: dict, key: str, default: float = 0) -> float:
    value = data.get(key)
    if value is None or value is False or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def calculate_development(data: dict) -> dict:
    units = data.get("devUnitMix") or []
    unit_lines = []
    for unit in units:
        count = float(unit.get("numberOfUnits") or 0)
        size = float(unit.get("avgSizeM2") or 0)
        price = float(unit.get("salePricePerUnit") or 0)
        unit_lines.append({
            "unitType": unit.get("unitType"),
            "numberOfUnits": count,
            "avgSizeM2": size,
            "salePricePerUnit": price,
            "gdv": count * price,
        })
    total_units = sum(line["numberOfUnits"] for line in unit_lines)
    total_gia = sum(line["numberOfUnits"] * line["avgSizeM2"] for line in unit_lines)
    total_gdv = sum(line["gdv"] for line in unit_lines)
    avg_per_unit = total_gdv / total_units if total_units else 0
    avg_per_m2 = total_gdv / total_gia if total_gia else 0

    acquisition_price = _n(data, "purchasePrice")
    rate_type = data.get("sdltRateType") or "residential"
    acquisition_sdlt = calculate_investment_sdlt(acquisition_price, data.get("buyerType") or "additional", rate_type)["total"]
    acquisition_legal = _n(data, "legalFees")
    acquisition_survey = _n(data, "surveyCosts")
    acquisition_total = acquisition_price + acquisition_sdlt + acquisition_legal + acquisition_survey

    build_cost = _n(data, "devBuildCostPerM2")
    construction_base = total_gia * build_cost
    abnormals = _n(data, "devAbnormals")
    contingency_pct = _n(data, "devContingencyPercent")
    construction_contingency = (construction_base + abnormals) * (contingency_pct / 100)
    construction_total = construction_base + abnormals + construction_contingency

    fee_architect = construction_total * _n(data, "devArchitectPercent") / 100
    fee_structural = construction_total * _n(data, "devStructuralEngineerPercent") / 100
    fee_qs = construction_total * _n(data, "devQsPercent") / 100
    fee_pm = construction_total * _n(data, "devProjectManagerPercent") / 100
    fee_planning = _n(data, "devPlanningConsultantFixed")
    fee_bc = _n(data, "devBuildingControlFixed")
    fee_warranty = total_gdv * _n(data, "devWarrantyPercent") / 100
    fee_sap = total_units * _n(data, "devSapEpcCostPerUnit")
    fee_party = _n(data, "devPartyWallCost")
    professional = fee_architect + fee_structural + fee_qs + fee_pm + fee_planning + fee_bc + fee_warranty + fee_sap + fee_party

    cil = total_gia * _n(data, "devCILRatePerM2")
    s106 = total_units * _n(data, "devS106PerUnit")
    affordable_pct = _n(data, "devAffordableHousingPercent")
    affordable = total_gdv * (affordable_pct / 100) * 0.5
    building_regs = _n(data, "devBuildingRegsFixed")
    planning_fee = _n(data, "devPlanningAppFee")
    planning_total = cil + s106 + building_regs + planning_fee
    net_gdv = total_gdv - affordable

    sales_agent = net_gdv * _n(data, "devSalesAgentPercent") / 100
    sales_legal = total_units * _n(data, "devSalesLegalPerUnit")
    show_home = _n(data, "devShowHomeCost")
    marketing = _n(data, "devMarketingCostsFixed") + total_units * _n(data, "devMarketingPerUnit") + show_home
    exit_total = sales_agent + sales_legal + marketing

    absorption = _n(data, "devAbsorptionRatePerMonth")
    implied_sales = total_units / absorption if absorption > 0 else 0
    sales_period = _n(data, "devSalesPeriodMonths") or implied_sales or 0
    vat = bool(data.get("devVATApplicable"))

    ltc_pct = _n(data, "devFinanceLTC")
    day1_pct = _n(data, "devFinanceDay1Percent")
    finance_rate = _n(data, "devFinanceRate")
    term = _n(data, "devFinanceTermMonths")
    arrangement_pct = _n(data, "devFinanceArrangementFeePercent")
    exit_pct = _n(data, "devFinanceExitFeePercent")
    monitoring = _n(data, "devFinanceMonitoringFeeMonthly")
    rolled = bool(data.get("devFinanceRolledUp"))
    costs_for_loan = acquisition_total + construction_total + professional + planning_total
    facility = costs_for_loan * ltc_pct / 100
    day1 = acquisition_price * day1_pct / 100
    drawdown = max(0.0, facility - day1)
    arrangement = facility * arrangement_pct / 100
    exit_fee = facility * exit_pct / 100
    monitoring_total = monitoring * term
    valuation_fee = _n(data, "devLenderValuationFee")
    years = term / 12
    rate_d = finance_rate / 100
    base_interest = day1 * rate_d * years + drawdown * rate_d * years * 0.5
    implied_build = max(0.0, term - (0 if _n(data, "devSalesPeriodMonths") else 6))
    allowed_sales = max(0.0, term - implied_build)
    overrun = max(0.0, sales_period - allowed_sales)
    overrun_interest = facility * rate_d * (overrun / 12)
    interest = base_interest + overrun_interest
    finance_total = arrangement + exit_fee + monitoring_total + interest + valuation_fee

    cost_ex = acquisition_total + construction_total + professional + planning_total + exit_total
    tdc = cost_ex + finance_total
    gross_profit = net_gdv - tdc
    profit_gdv = (gross_profit / net_gdv * 100) if net_gdv else 0
    profit_cost = (gross_profit / tdc * 100) if tdc else 0
    serviced = 0 if rolled else interest
    equity = max(0.0, cost_ex - facility + serviced)
    peak = facility + (interest if rolled else 0)
    ltgdv = (peak / net_gdv * 100) if net_gdv else 0
    ltc = (facility / cost_ex * 100) if cost_ex else 0
    roe = (gross_profit / equity * 100) if equity else 0
    annualised = roe * (12 / term) if equity and term else 0
    irr = 0.0
    if equity > 0 and term > 0 and gross_profit > -equity:
        multiple = (equity + gross_profit) / equity
        if multiple > 0:
            monthly = math.pow(multiple, 1 / term) - 1
            irr = (math.pow(1 + monthly, 12) - 1) * 100

    target = 20
    other = construction_total + professional + planning_total + exit_total + finance_total + acquisition_legal + acquisition_survey
    rlv_acq = net_gdv / (1 + target / 100) - other
    sdlt_rate = (acquisition_sdlt / acquisition_price) if acquisition_price else 0
    rlv = max(0.0, rlv_acq / (1 + sdlt_rate))
    premium = rlv - acquisition_price

    stack_rows = [
        ("Acquisition", acquisition_total),
        ("Construction", construction_total),
        ("Professional Fees", professional),
        ("Planning Obligations", planning_total),
        ("Finance", finance_total),
        ("Exit / Sales", exit_total),
    ]
    denom = tdc if tdc else 1
    cost_stack = [
        {"label": label, "amount": r0(amount), "percentOfTDC": r2(amount / denom * 100)}
        for label, amount in stack_rows
    ]

    flags = []
    if profit_cost < 15:
        flags.append({"severity": "danger", "message": f"Profit on cost is {profit_cost:.1f}% — below the 15% viability floor lenders expect."})
    elif profit_cost < 20:
        flags.append({"severity": "warn", "message": f"Profit on cost is {profit_cost:.1f}% — below the 20% viability benchmark; tight margin."})
    if ltgdv > 75:
        flags.append({"severity": "danger", "message": f"LTGDV is {ltgdv:.1f}% — most development lenders cap at 70%. Funding package unlikely."})
    elif ltgdv > 70:
        flags.append({"severity": "warn", "message": f"LTGDV is {ltgdv:.1f}% — at the upper end of lender appetite."})
    if contingency_pct < 5:
        flags.append({"severity": "warn", "message": f"Construction contingency is {contingency_pct:.1f}% — 10% is the usual buffer."})
    if rlv < acquisition_price and acquisition_price > 0:
        flags.append({
            "severity": "warn",
            "message": (
                f"Residual land value (£{r0(rlv):,}) is below your purchase price "
                f"(£{r0(acquisition_price):,}) — the site price is above the appraisal."
            ),
        })
    affordable_triggered = total_units >= 10
    if affordable_triggered and affordable_pct == 0:
        flags.append({
            "severity": "warn",
            "message": f"Scheme has {r0(total_units)} units — 10 or more often triggers an affordable-housing requirement. None is modelled.",
        })
    if total_units == 0 or total_gia == 0:
        flags.append({"severity": "info", "message": "Add at least one unit row with size and sale price to produce a full appraisal."})
    if term < 12:
        flags.append({"severity": "info", "message": f"Finance term is {r0(term)} months — most facilities are 12–24 months. Confirm this matches the build programme."})
    if overrun > 0:
        flags.append({
            "severity": "warn",
            "message": (
                f"Sales period ({sales_period:.1f} months) exceeds the facility allowance by {overrun:.1f} months. "
                f"Extra interest of £{r0(overrun_interest):,} is included."
            ),
        })
    if absorption > 0 and total_units > 0 and absorption < 0.5:
        flags.append({"severity": "warn", "message": f"Absorption of {absorption:.2f} units a month is slow. Check demand before relying on it."})
    if vat:
        flags.append({"severity": "info", "message": "VAT is flagged. Enter costs net of recoverable VAT and include VAT in the end value where it is charged."})

    score = 0.0
    score += min(50, max(0, profit_cost * 2))
    if profit_gdv >= 20:
        score += 15
    elif profit_gdv >= 15:
        score += 10
    elif profit_gdv >= 12:
        score += 5
    if 0 < ltgdv < 60:
        score += 15
    elif ltgdv < 65:
        score += 10
    elif ltgdv < 70:
        score += 5
    elif ltgdv >= 75:
        score -= 10
    if contingency_pct >= 10:
        score += 10
    elif contingency_pct >= 5:
        score += 5
    if premium > 0 and acquisition_price > 0:
        ratio = premium / acquisition_price
        if ratio >= 0.10:
            score += 10
        elif ratio >= 0.05:
            score += 5
    elif premium < 0:
        score -= 5
    score -= sum(1 for flag in flags if flag["severity"] == "danger") * 10
    score = max(0, min(100, r0(score)))
    if score >= 85:
        label = "Excellent"
    elif score >= 70:
        label = "Good"
    elif score >= 55:
        label = "Fair"
    elif score >= 35:
        label = "Weak"
    else:
        label = "Poor"

    def lines():
        out = []
        for line in unit_lines:
            out.append({
                **line,
                "numberOfUnits": line["numberOfUnits"],
                "avgSizeM2": r0(line["avgSizeM2"]),
                "salePricePerUnit": r0(line["salePricePerUnit"]),
                "gdv": r0(line["gdv"]),
            })
        return out

    return {
        "totalUnits": total_units,
        "totalGIA": r0(total_gia),
        "totalGDV": r0(total_gdv),
        "avgGDVPerUnit": r0(avg_per_unit),
        "avgGDVPerM2": r0(avg_per_m2),
        "unitLines": lines(),
        "acquisitionPrice": r0(acquisition_price),
        "acquisitionSDLT": r0(acquisition_sdlt),
        "acquisitionLegal": r0(acquisition_legal),
        "acquisitionSurvey": r0(acquisition_survey),
        "acquisitionTotal": r0(acquisition_total),
        "sdltRateTypeUsed": rate_type if rate_type in {"residential", "non-residential", "mixed-use"} else "residential",
        "constructionBase": r0(construction_base),
        "constructionAbnormals": r0(abnormals),
        "constructionContingency": r0(construction_contingency),
        "constructionTotal": r0(construction_total),
        "buildCostPerM2Used": r0(build_cost),
        "feeArchitect": r0(fee_architect),
        "feeStructural": r0(fee_structural),
        "feeQS": r0(fee_qs),
        "feePM": r0(fee_pm),
        "feePlanningConsultant": r0(fee_planning),
        "feeBuildingControl": r0(fee_bc),
        "feeWarranty": r0(fee_warranty),
        "feeSapEpc": r0(fee_sap),
        "feePartyWall": r0(fee_party),
        "professionalFeesTotal": r0(professional),
        "cilTotal": r0(cil),
        "s106Total": r0(s106),
        "affordableHousingDiscount": r0(affordable),
        "buildingRegsFee": r0(building_regs),
        "planningAppFee": r0(planning_fee),
        "planningObligationsTotal": r0(planning_total),
        "salesAgentFee": r0(sales_agent),
        "salesLegalTotal": r0(sales_legal),
        "marketingTotal": r0(marketing),
        "showHomeCost": r0(show_home),
        "exitCostsTotal": r0(exit_total),
        "salesPeriodMonths": r2(sales_period),
        "absorptionRatePerMonth": r2(absorption),
        "impliedSalesPeriodMonths": r2(implied_sales),
        "vatApplicable": vat,
        "financeFacilityLoan": r0(facility),
        "financeDay1Drawdown": r0(day1),
        "financeArrangementFee": r0(arrangement),
        "financeExitFee": r0(exit_fee),
        "financeMonitoringTotal": r0(monitoring_total),
        "financeInterest": r0(interest),
        "financeValuationFee": r0(valuation_fee),
        "financeCostTotal": r0(finance_total),
        "financeTermMonths": term,
        "financeRateUsed": finance_rate,
        "financeRolledUp": rolled,
        "financeSalesOverrunInterest": r0(overrun_interest),
        "totalCostExFinance": r0(cost_ex),
        "totalDevelopmentCost": r0(tdc),
        "costStack": cost_stack,
        "grossProfit": r0(gross_profit),
        "profitOnGDV": r2(profit_gdv),
        "profitOnCost": r2(profit_cost),
        "equityRequired": r0(equity),
        "peakFunding": r0(peak),
        "ltgdv": r2(ltgdv),
        "ltc": r2(ltc),
        "roe": r2(roe),
        "annualisedROI": r2(annualised),
        "irr": r2(irr),
        "residualLandValue": r0(rlv),
        "landPremiumOverAsk": r0(premium),
        "rlvProfitTargetPercent": target,
        "flags": flags,
        "affordableHousingTriggered": affordable_triggered,
        "dealScore": score,
        "dealScoreLabel": label,
    }
