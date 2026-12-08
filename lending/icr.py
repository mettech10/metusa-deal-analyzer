"""
Buy-to-let interest coverage ratio (ICR) stress test — pure functions.

    calculate_icr(rent_pcm, purchase_price_or_value, pay_rate, *, loan=None,
                  max_ltv=None, fix_years=2, borrower='basic_rate',
                  icr_override=None, profile=None) -> dict

All thresholds live in lending/params.json (per lender profile) with the
PRA SS13/16 source. Rates are fractions (0.055 = 5.5%).
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Optional

BORROWERS = ("basic_rate", "higher_additional", "limited_company")
_PARAMS = Path(__file__).parent / "params.json"


class IcrError(ValueError):
    """Invalid input → 422."""


@lru_cache(maxsize=1)
def load_icr_params() -> dict:
    return json.loads(_PARAMS.read_text(encoding="utf-8"))


def _profile(name: Optional[str]) -> tuple[str, dict]:
    params = load_icr_params()
    key = name or params["default_profile"]
    if key not in params["profiles"]:
        raise IcrError(f"unknown lender profile '{key}'")
    return key, params["profiles"][key]


def _r2(x: Decimal) -> float:
    return float(x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _d(x) -> Decimal:
    return Decimal(str(x))


def stress_rate(pay_rate: float, fix_years: Optional[float], profile: Optional[str] = None) -> float:
    """max(floor, pay + uplift) for fixes under 5 years / variable; pay rate for 5-year+ fixes."""
    _, p = _profile(profile)
    pay = _d(pay_rate)
    if fix_years is not None and _d(fix_years) >= _d(p["five_year_fix_min_years"]) and p["five_year_fix_stress"] == "pay_rate":
        return float(pay)
    return float(max(_d(p["stress_floor_rate"]), pay + _d(p["stress_uplift_pp"])))


def calculate_icr(
    rent_pcm,
    purchase_price_or_value,
    pay_rate,
    *,
    loan=None,
    max_ltv=None,
    fix_years: Optional[float] = 2,
    borrower: str = "basic_rate",
    icr_override=None,
    profile: Optional[str] = None,
) -> dict:
    try:
        rent = _d(rent_pcm)
        price = _d(purchase_price_or_value)
        pay = _d(pay_rate)
    except Exception as exc:  # noqa: BLE001
        raise IcrError("rent_pcm, purchase_price_or_value and pay_rate must be numbers") from exc
    if rent <= 0:
        raise IcrError("rent_pcm must be greater than 0")
    if price <= 0:
        raise IcrError("purchase_price_or_value must be greater than 0")
    if pay < 0:
        raise IcrError("pay_rate must be 0 or more")
    if borrower not in BORROWERS:
        raise IcrError(f"borrower must be one of {', '.join(BORROWERS)}")
    if fix_years is not None and _d(fix_years) <= 0:
        raise IcrError("fix_years must be positive, or null for variable")

    profile_key, p = _profile(profile)
    ltv = _d(max_ltv) if max_ltv is not None else _d(p["default_max_ltv"])
    if not (0 < ltv <= 1):
        raise IcrError("max_ltv must be between 0 and 1")
    required = _d(icr_override) if icr_override is not None else _d(p["required_icr"][borrower])
    if required <= 0:
        raise IcrError("icr_override must be greater than 0")

    stress = _d(stress_rate(float(pay), fix_years, profile_key))
    annual_rent = rent * 12
    max_loan_ltv = price * ltv
    max_loan_icr = annual_rent / (required * stress) if stress > 0 else None
    if max_loan_icr is None or max_loan_ltv <= max_loan_icr:
        max_loan, limited_by = max_loan_ltv, "ltv"
    else:
        max_loan, limited_by = max_loan_icr, "icr"

    assumed_loan = _d(loan) if loan is not None else max_loan_ltv
    if assumed_loan < 0:
        raise IcrError("loan must be 0 or more")
    icr_actual = annual_rent / (assumed_loan * stress) if assumed_loan > 0 and stress > 0 else None
    passes = icr_actual is None or icr_actual >= required
    rent_needed = assumed_loan * stress * required / 12

    fixed_5 = fix_years is not None and _d(fix_years) >= _d(p["five_year_fix_min_years"])
    assumptions = [
        p["notes"]["basis"],
        p["notes"]["stress"],
        p["notes"]["required_icr"],
        "Rent is the gross rent you entered (not void-adjusted), as lenders value it.",
        "Portfolio landlords (4+ mortgaged BTL properties) face extra lender tests that are not modelled.",
    ]
    if icr_override is not None:
        assumptions.append(f"Required ICR overridden to {float(required) * 100:.0f}%.")

    return {
        "stress_rate": float(stress),
        "stress_basis": "pay_rate_5yr_fix" if fixed_5 and p["five_year_fix_stress"] == "pay_rate" else "max_floor_or_pay_plus_uplift",
        "required_icr": float(required),
        "icr_actual": None if icr_actual is None else _r2(icr_actual * 100) / 100,
        "icr_actual_pct": None if icr_actual is None else _r2(icr_actual * 100),
        "passes": passes,
        "loan": _r2(assumed_loan),
        "max_loan_ltv": _r2(max_loan_ltv),
        "max_loan_icr": None if max_loan_icr is None else _r2(max_loan_icr),
        "max_loan": _r2(max_loan),
        "limited_by": limited_by,
        "max_ltv_icr": None if max_loan_icr is None else float((max_loan_icr / price).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
        "rent_needed_pcm": _r2(rent_needed),
        "borrower": borrower,
        "fix_years": None if fix_years is None else float(fix_years),
        "profile": profile_key,
        "assumptions": assumptions,
        "rules_version": load_icr_params()["rules_version"],
        "source_url": load_icr_params()["source"]["url"],
    }
