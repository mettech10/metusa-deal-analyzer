"""Single-let and HMO running costs on the shared buy-and-hold path.

Gross yield uses contract rent. Net yield is rent collected minus running
costs, divided by price, and excludes finance.
"""

from __future__ import annotations

from engine.money import r2


def running_costs(data: dict, *, contract_annual: float, is_hmo: bool, sa_monthly_op: float, is_brr_sa: bool) -> dict:
    rent = float(data.get("monthlyRent") or 0)
    management = rent * float(data.get("managementFeePercent") or 0) / 100
    insurance = float(data.get("insurance") or 0) / 12
    if float(data.get("maintenancePercent") or 0) > 0:
        maintenance_annual = contract_annual * float(data["maintenancePercent"]) / 100
    elif float(data.get("maintenance") or 0) > 0:
        maintenance_annual = float(data["maintenance"])
    else:
        maintenance_annual = contract_annual * 0.10
    maintenance = maintenance_annual / 12
    ground = float(data.get("groundRent") or 0) / 12
    bills = float(data.get("bills") or 0) + float(data.get("councilTax") or 0)
    term = float(data["hmoLicenceTermYears"]) if data.get("hmoLicenceTermYears") and float(data["hmoLicenceTermYears"]) > 0 else 5
    licence_annual = (float(data["hmoLicenceCost"]) / term) if is_hmo and data.get("hmoLicenceCost") else 0
    licence_monthly = licence_annual / 12
    if is_brr_sa:
        monthly = sa_monthly_op
    else:
        monthly = r2(management + insurance + maintenance + ground + bills + licence_monthly)
    return {
        "monthlyRunningCosts": monthly,
        "annualRunningCosts": r2(monthly * 12),
        "hmoLicenceAnnual": licence_annual,
        "hmoLicenceTermYears": term,
    }
