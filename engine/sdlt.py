"""England SDLT, marginal, methodology 2026.12-v1.

Additional-dwelling bands are the standard residential bands plus the 5 point
higher rates. A price under £40,000 does not take that surcharge. Company,
non-resident, mixed-use, Wales and Scotland are calculated as an illustration
and flagged for an adviser.
"""

from __future__ import annotations

import math

from engine.money import r0

_STANDARD = (
    (125_000, 0.00, "Up to 125,000"),
    (250_000, 0.02, "125,001 - 250,000"),
    (925_000, 0.05, "250,001 - 925,000"),
    (1_500_000, 0.10, "925,001 - 1,500,000"),
    (math.inf, 0.12, "Over 1,500,000"),
)
_NON_RES = (
    (150_000, 0.00, "Up to 150,000 (non-res)"),
    (250_000, 0.02, "150,001 - 250,000 (non-res)"),
    (math.inf, 0.05, "Over 250,000 (non-res)"),
)
_FTB = (
    (300_000, 0.00, "Up to 300,000"),
    (500_000, 0.05, "300,001 - 500,000"),
)

_ADVISER_BUYERS = {"company", "non-resident", "non_resident", "nonresident"}


def _marginal(price: float, bands: tuple, surcharge: float = 0.0) -> tuple[int, list[dict]]:
    remaining = price
    total = 0.0
    breakdown: list[dict] = []
    prev = 0.0
    for threshold, rate, label in bands:
        width = remaining if threshold is math.inf else threshold - prev
        taxable = min(remaining, width)
        if taxable <= 0:
            break
        tax = taxable * (rate + surcharge)
        if tax > 0:
            breakdown.append({"band": label, "tax": r0(tax)})
        total += tax
        remaining -= taxable
        prev = threshold
        if threshold is math.inf:
            break
    return r0(total), breakdown


def _normalise_rate(rate_type: str | None) -> str:
    token = (rate_type or "residential").strip().lower().replace("_", "-")
    if token in {"non-residential", "nonresidential", "commercial"}:
        return "non-residential"
    if token in {"mixed-use", "mixed"}:
        return "mixed-use"
    return "residential"


def _normalise_buyer(buyer_type: str | None) -> str:
    token = (buyer_type or "additional").strip().lower().replace("_", "-")
    aliases = {
        "investment": "additional",
        "additional-dwelling": "additional",
        "first-time-buyer": "first-time",
        "ftb": "first-time",
        "homeowner": "standard",
        "standard-residential": "standard",
    }
    return aliases.get(token, token)


def calculate_sdlt(price: float, buyer_type: str, rate_type: str = "residential") -> dict:
    """Amount plus breakdown. Does not apply the investment-purchase FTB rule."""
    price = float(price or 0)
    buyer = _normalise_buyer(buyer_type)
    rate = _normalise_rate(rate_type)
    if price <= 0:
        return {"total": 0, "breakdown": []}
    if rate in {"non-residential", "mixed-use"}:
        total, breakdown = _marginal(price, _NON_RES)
        return {"total": total, "breakdown": breakdown}
    if price < 40_000:
        total, breakdown = _marginal(price, _STANDARD, 0)
        return {"total": total, "breakdown": breakdown}
    if buyer == "first-time" and price <= 500_000:
        total, breakdown = _marginal(price, _FTB)
        return {"total": total, "breakdown": breakdown}
    surcharge = 0.05 if buyer == "additional" else 0.0
    if buyer == "additional" and price <= 125_000:
        tax = price * surcharge
        return {"total": r0(tax), "breakdown": [{"band": "Up to 125,000", "tax": r0(tax)}]}
    total, breakdown = _marginal(price, _STANDARD, surcharge)
    return {"total": total, "breakdown": breakdown}


def calculate_investment_sdlt(price: float, buyer_type: str, rate_type: str | None = "residential") -> dict:
    """A first purchase held as an investment pays standard rates, not relief and not the surcharge."""
    buyer = _normalise_buyer(buyer_type)
    if buyer == "first-time":
        buyer = "standard"
    return calculate_sdlt(price, buyer, rate_type or "residential")


def sdlt_check(
    price: float,
    buyer_type: str,
    rate_type: str | None = "residential",
    jurisdiction: str | None = "england",
    *,
    investment: bool = True,
) -> dict:
    """The C2 ``checks.sdlt`` object."""
    buyer = _normalise_buyer(buyer_type)
    rate = _normalise_rate(rate_type)
    nation = (jurisdiction or "england").strip().lower()
    if investment:
        calc_buyer = "standard" if buyer == "first-time" else buyer
    else:
        calc_buyer = buyer
    if calc_buyer in _ADVISER_BUYERS:
        amount_buyer = "additional"
    else:
        amount_buyer = calc_buyer
    result = calculate_sdlt(float(price or 0), amount_buyer, rate)

    reasons: list[str] = []
    if buyer in _ADVISER_BUYERS or calc_buyer in _ADVISER_BUYERS:
        reasons.append("This buyer type needs an adviser to confirm the rate.")
    if rate == "mixed-use":
        reasons.append("Mixed-use purchases need an adviser to confirm which bands apply.")
    if nation in {"wales", "scotland", "cymru"}:
        reasons.append(f"{nation.title()} has its own transaction tax. The figure is an England illustration only.")

    if rate in {"non-residential", "mixed-use"}:
        regime = "non_residential"
    elif amount_buyer == "additional" and float(price or 0) >= 40_000:
        regime = "england_additional_dwelling"
    else:
        regime = "england_standard"

    payload = {
        "amount": result["total"],
        "method": "marginal",
        "regime": regime,
        "needsAdviserCheck": bool(reasons),
    }
    if reasons:
        payload["reason"] = " ".join(reasons)
    return payload
