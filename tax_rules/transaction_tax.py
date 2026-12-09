"""
Pure transaction-tax calculator for UK residential and English
non-residential purchases.

    calculate_transaction_tax(price, nation, buyer, as_of=None) -> dict

All bands, rates and dates live in ``params/<year>.json`` (data, not code),
each table with its ``source_url`` and ``effective_from``. The FE mirror
(dealcheck-uk ``lib/tax/transactionTax.ts``) reads a byte-identical copy and
tests against the same ``tests/fixtures/tax_golden.json`` vectors.

buyer = {
    "type": "individual" | "company",
    "uk_resident": bool,             # default True
    "first_time_buyer": bool,        # default False
    "additional_dwelling": bool,     # default True (investment), False if first_time_buyer
    "property_use": "residential" | "mixed" | "non_residential",
    "company_relief_from_17pc": bool # default True (property rental business relief)
}
"""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

NATIONS = ("england", "scotland", "wales")
_PARAMS_DIR = Path(__file__).parent / "params"
_CENT = Decimal("0.01")


class TransactionTaxError(ValueError):
    """Bad input (unknown nation, unsupported use, no rules for the date)."""


@lru_cache(maxsize=None)
def _load_all() -> tuple[dict, ...]:
    files = sorted(_PARAMS_DIR.glob("*.json"))
    return tuple(json.loads(f.read_text(encoding="utf-8")) for f in files)


def load_params(as_of: date | None = None) -> dict:
    """Latest params file whose ``valid_from`` is on or before ``as_of``."""
    when = as_of or date.today()
    usable = [p for p in _load_all() if date.fromisoformat(p["valid_from"]) <= when]
    if not usable:
        raise TransactionTaxError(f"No transaction-tax rules in force on {when.isoformat()}")
    return max(usable, key=lambda p: p["valid_from"])


def _d(x: Any) -> Decimal:
    return Decimal(str(x))


def _money(x: Decimal) -> Decimal:
    return x.quantize(_CENT, rounding=ROUND_HALF_UP)


def _gbp(x: Decimal | int) -> str:
    return f"£{int(x):,}"


def _banded(price: Decimal, bands: list[dict], surcharge: Decimal, label: str) -> tuple[Decimal, list[dict]]:
    rows: list[dict] = []
    total = Decimal(0)
    lower = Decimal(0)
    for band in bands:
        upper = None if band["up_to"] is None else _d(band["up_to"])
        top = price if upper is None else min(price, upper)
        slice_ = top - lower
        if slice_ <= 0:
            break
        rate = _d(band["rate"]) + surcharge
        amount = _money(slice_ * rate)
        span = f"{_gbp(lower + (1 if lower else 0))}–{_gbp(upper)}" if upper is not None else f"over {_gbp(lower)}"
        rows.append({"band": f"{label} {span}", "rate": float(rate), "amount": float(amount)})
        total += amount
        if upper is None or price <= upper:
            break
        lower = upper
    return total, rows


def _norm_buyer(buyer: dict | None) -> dict:
    b = dict(buyer or {})
    t = b.get("type", "individual")
    if t not in ("individual", "company"):
        raise TransactionTaxError("buyer.type must be 'individual' or 'company'")
    use = b.get("property_use", "residential")
    if use not in ("residential", "mixed", "non_residential"):
        raise TransactionTaxError("buyer.property_use must be residential, mixed or non_residential")
    return {
        "type": t,
        "uk_resident": bool(b.get("uk_resident", True)),
        "first_time_buyer": bool(b.get("first_time_buyer", False)),
        # A first-time buyer by definition owns no other dwelling.
        "additional_dwelling": bool(b.get("additional_dwelling", not b.get("first_time_buyer", False))),
        "property_use": use,
        "company_relief_from_17pc": bool(b.get("company_relief_from_17pc", True)),
    }


def calculate_transaction_tax(
    price: float | int | Decimal,
    nation: str,
    buyer: dict | None = None,
    as_of: date | None = None,
) -> dict:
    nation = (nation or "").strip().lower()
    if nation not in NATIONS:
        raise TransactionTaxError(f"nation must be one of {', '.join(NATIONS)}")
    p = _d(price)
    if p < 0:
        raise TransactionTaxError("price must be >= 0")
    b = _norm_buyer(buyer)
    params = load_params(as_of)
    rules = params[nation]
    notes: list[str] = []
    sources: list[str] = []

    def use(table: dict) -> dict:
        if table["source_url"] not in sources:
            sources.append(table["source_url"])
        if not table.get("verified", False):
            note = f"{rules['tax_name']}: {table.get('verification_note', 'rate table not re-verified')}"
            if note not in notes:
                notes.append(note)
        return table

    if nation == "england":
        total, rows, name = _england(p, b, rules, use, notes)
    elif nation == "scotland":
        total, rows, name = _scotland(p, b, rules, use, notes)
    else:
        total, rows, name = _wales(p, b, rules, use, notes)

    review_by = date.fromisoformat(params["review_by"])
    if (as_of or date.today()) >= review_by:
        notes.append(f"Rules version {params['rules_version']} is due for review (after {review_by.isoformat()}).")

    tax = _money(total)
    return {
        "tax": float(tax),
        "tax_name": name,
        "nation": nation,
        "effective_rate": float(_money(tax / p * 100)) if p > 0 else 0.0,
        "breakdown": rows,
        "rules_version": params["rules_version"],
        "notes": notes,
        "sources": sources,
        "buyer": b,
    }


def _england(p: Decimal, b: dict, r: dict, use, notes: list[str]):
    if b["property_use"] != "residential":
        t = use(r["non_residential"])
        total, rows = _banded(p, t["bands"], Decimal(0), "Non-residential")
        if not b["uk_resident"]:
            notes.append("Non-resident surcharge applies to residential property only.")
        return total, rows, "SDLT"

    is_company = b["type"] == "company"
    non_res = Decimal(0)
    if not b["uk_resident"]:
        non_res = _d(use(r["non_resident"])["surcharge"])

    if is_company:
        flat = use(r["corporate_flat"])
        if p > _d(flat["threshold_exclusive"]) and not b["company_relief_from_17pc"]:
            rate = _d(flat["rate"]) + non_res
            amount = _money(p * rate)
            label = f"Corporate flat rate {int(_d(flat['rate']) * 100)}%"
            if non_res:
                label += " + non-resident 2%"
            return amount, [{"band": f"{label} on {_gbp(p)}", "rate": float(rate), "amount": float(amount)}], "SDLT"
        if p > _d(flat["threshold_exclusive"]):
            notes.append("17% corporate rate disapplied (relief claimed, e.g. property rental business); higher rates apply.")

    higher = r["higher_rates"]
    additional = is_company or b["additional_dwelling"]
    if additional and p >= _d(higher["minimum_price"]):
        use(higher)
        use(r["residential"])
        if b["first_time_buyer"]:
            notes.append("First-time buyer relief cannot apply to an additional dwelling or company purchase; ignored.")
        surcharge = _d(higher["surcharge"]) + non_res
        total, rows = _banded(p, r["residential"]["bands"], surcharge, "Higher rates")
        return total, rows, "SDLT"
    if additional:
        notes.append(f"Below {_gbp(_d(higher['minimum_price']))}: higher rates do not apply.")

    ftb = r["first_time_buyer"]
    if b["first_time_buyer"] and not is_company and not b["additional_dwelling"]:
        use(ftb)
        if p <= _d(ftb["max_price"]):
            total, rows = _banded(p, ftb["bands"], non_res, "First-time buyer")
            return total, rows, "SDLT"
        notes.append(f"First-time buyer relief not available above {_gbp(_d(ftb['max_price']))}; standard rates apply.")

    use(r["residential"])
    total, rows = _banded(p, r["residential"]["bands"], non_res, "Standard")
    return total, rows, "SDLT"


def _scotland(p: Decimal, b: dict, r: dict, use, notes: list[str]):
    if b["property_use"] != "residential":
        raise TransactionTaxError("Non-residential LBTT is not modelled yet")
    if not b["uk_resident"]:
        notes.append("LBTT has no non-resident surcharge.")
    bands = [dict(x) for x in use(r["residential"])["bands"]]
    is_company = b["type"] == "company"
    ads_applies = is_company or b["additional_dwelling"]

    if b["first_time_buyer"] and not ads_applies:
        ftb = use(r["first_time_buyer"])
        nil_to = ftb["nil_band_to"]
        bands = [{"up_to": nil_to, "rate": 0}] + [x for x in bands if x["up_to"] is None or x["up_to"] > nil_to]
    elif b["first_time_buyer"]:
        notes.append("First-time buyer relief cannot apply where ADS is due; ignored.")

    total, rows = _banded(p, bands, Decimal(0), "LBTT")
    name = "LBTT"
    ads = r["ads"]
    if ads_applies and p >= _d(ads["minimum_price"]):
        use(ads)
        amount = _money(p * _d(ads["rate"]))
        rows.append({"band": f"ADS {int(_d(ads['rate']) * 100)}% of {_gbp(p)}", "rate": float(ads["rate"]), "amount": float(amount)})
        total += amount
        name = "LBTT + ADS"
    elif ads_applies:
        notes.append(f"Below {_gbp(_d(ads['minimum_price']))}: ADS does not apply.")
    return total, rows, name


def _wales(p: Decimal, b: dict, r: dict, use, notes: list[str]):
    if b["property_use"] != "residential":
        raise TransactionTaxError("Non-residential LTT is not modelled yet")
    if not b["uk_resident"]:
        notes.append("LTT has no non-resident surcharge.")
    if b["first_time_buyer"]:
        notes.append("LTT has no first-time buyer relief.")
    higher = r["higher_rates"]
    if (b["type"] == "company" or b["additional_dwelling"]) and p >= _d(higher["minimum_price"]):
        total, rows = _banded(p, use(higher)["bands"], Decimal(0), "Higher rates")
        return total, rows, "LTT"
    total, rows = _banded(p, use(r["residential"])["bands"], Decimal(0), "Main rates")
    return total, rows, "LTT"
