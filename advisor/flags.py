"""Deal-killer flags, in the order fixed by 00-advisor-policy.md.

The policy file is the source of the order. Codes below match that numbered
list one-for-one. ``sort_flags`` is what the review endpoint uses, so a model
that returns flags in any order still comes out in policy order.
"""

from __future__ import annotations

import re
from typing import Any

# 1..8 from "What to flag, in this order (deal-killers first)".
FLAG_ORDER = (
    "permission_legality",
    "stale_law",
    "refinance_75",
    "cashflow",
    "roi",
    "valuation",
    "demand",
    "missing_data",
)

FLAG_TITLES = {
    "permission_legality": "Permission and legality",
    "stale_law": "Stale-law risk",
    "refinance_75": "Fails the 75% refinance test",
    "cashflow": "Negative or near-zero monthly cash flow",
    "roi": "ROI below the target for this strategy",
    "valuation": "Valuation not supported",
    "demand": "Weak demand evidence",
    "missing_data": "Missing data that blocks a verdict",
}

# Near-zero is the policy's phrase; it does not give a pound figure.
# Under £50 a month is treated as near-zero: it does not survive a void.
NEAR_ZERO_CASHFLOW_GBP = 50
ROI_TARGET_PERCENT = 20.0
BMV_TARGET_PERCENT = 20.0

_SEVERITY_RANK = {"info": 0, "warning": 1, "deal_killer": 2}

_STALE_PATTERNS = (
    re.compile(r"\bsection\s*21\b", re.IGNORECASE),
    re.compile(r"\bassured shorthold\b", re.IGNORECASE),
    re.compile(r"\basts?\b", re.IGNORECASE),
    re.compile(r"\bmultiple dwellings relief\b", re.IGNORECASE),
    re.compile(r"flat\s+\d+(\.\d+)?\s*%", re.IGNORECASE),
)

_VALID_LICENCE = {"yes", "true", "licensed", "valid", "current", "granted", "live"}


def _order_index(code: str) -> int:
    try:
        return FLAG_ORDER.index(code)
    except ValueError:
        return len(FLAG_ORDER)


def sort_flags(flags: list[dict]) -> list[dict]:
    """Stable sort into policy order. Unknown codes keep their relative order at the end."""
    decorated = [(_order_index(str(flag.get("code") or "")), index, flag) for index, flag in enumerate(flags)]
    decorated.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in decorated]


def _flag(code: str, severity: str, detail: str, title: str | None = None) -> dict:
    if severity not in _SEVERITY_RANK:
        severity = "warning"
    return {
        "code": code,
        "severity": severity,
        "title": title or FLAG_TITLES.get(code, code),
        "detail": detail,
    }


def merge_flags(primary: list[dict], extra: list[dict]) -> list[dict]:
    """Combine flag lists by code. The higher severity wins; primary detail is kept when set."""
    merged: dict[str, dict] = {}
    order: list[str] = []
    for flag in list(primary) + list(extra):
        code = str(flag.get("code") or "").strip()
        if not code:
            continue
        normalised = _flag(
            code,
            str(flag.get("severity") or "warning"),
            str(flag.get("detail") or "").strip(),
            str(flag.get("title") or "").strip() or None,
        )
        existing = merged.get(code)
        if existing is None:
            merged[code] = normalised
            order.append(code)
            continue
        if _SEVERITY_RANK[normalised["severity"]] > _SEVERITY_RANK[existing["severity"]]:
            existing["severity"] = normalised["severity"]
        extra_detail = normalised.get("detail") or ""
        if extra_detail and extra_detail not in (existing.get("detail") or ""):
            existing["detail"] = (existing.get("detail") or "").rstrip()
            existing["detail"] = f"{existing['detail']} {extra_detail}".strip()
        if not existing.get("title") and normalised.get("title"):
            existing["title"] = normalised["title"]
    return sort_flags([merged[code] for code in order])


def normalise_model_flags(raw: Any) -> list[dict]:
    """Accept the model's flag array and drop entries with no code."""
    if not isinstance(raw, list):
        return []
    flags = []
    allowed = set(FLAG_ORDER)
    for item in raw:
        if isinstance(item, str):
            code = item.strip()
            if code in allowed:
                flags.append(_flag(code, "warning", ""))
            continue
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()
        if code not in allowed:
            continue
        severity = str(item.get("severity") or "").strip().lower()
        if severity not in _SEVERITY_RANK:
            severity = "deal_killer" if code in {
                "permission_legality", "stale_law", "refinance_75", "cashflow",
            } else "info" if code == "missing_data" else "warning"
        flags.append(_flag(code, severity, str(item.get("detail") or ""), str(item.get("title") or "") or None))
    return flags


def verdict_from_flags(model_verdict: str | None, flags: list[dict]) -> str:
    """Clamp the model verdict so a deal-killer cannot come back as go."""
    verdict = (model_verdict or "").strip().lower()
    if verdict not in {"go", "caution", "stop"}:
        verdict = "caution"
    severities = {flag.get("severity") for flag in flags}
    if "deal_killer" in severities:
        return "stop"
    if "warning" in severities and verdict == "go":
        return "caution"
    return verdict


def verdict_label(verdict: str, flags: list[dict]) -> str:
    """Policy vocabulary. Three API verdicts cover the four phrases."""
    if verdict == "go":
        return "Looks workable"
    if verdict == "stop":
        return "Do not proceed on current facts"
    codes = {flag.get("code") for flag in flags}
    if codes & {"permission_legality", "stale_law", "refinance_75", "missing_data"}:
        return "Conditional"
    if codes & {"roi", "valuation", "demand", "cashflow"}:
        return "Weak"
    return "Conditional"


def _money(value: float | None) -> str:
    if value is None:
        return "unknown"
    return f"£{value:,.0f}"


def _scan_stale(text: str) -> str | None:
    if not text:
        return None
    for pattern in _STALE_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(0)
    return None


def _licence_ok(value: Any) -> bool:
    if value is True:
        return True
    if value is None or value is False:
        return False
    return str(value).strip().lower() in _VALID_LICENCE


def detect_flags(deal: dict | None, user_text: str = "") -> tuple[list[dict], list[str]]:
    """Flags and a missing-data list from the stored deal, not from the model.

    Returns ``(flags, missing_data)``. Flags are already in policy order.
    ``deal`` may be None when the user is asking a general question.
    """
    flags: list[dict] = []
    missing: list[str] = []
    signals = (deal or {}).get("signals") or {}
    engine = (deal or {}).get("engine") or {}
    strategy = ((deal or {}).get("strategy") or "") if deal else ""
    blob = "\n".join(
        part for part in (
            str((deal or {}).get("text_blob") or ""),
            user_text or "",
        ) if part
    )

    # 1. Permission and legality
    if strategy == "hmo":
        if not _licence_ok(signals.get("licence_status")):
            flags.append(_flag(
                "permission_legality",
                "deal_killer",
                "This is an HMO strategy and the analysis does not show a current licence. "
                "Mandatory licensing (5 or more occupants, 2 or more households) plus any "
                "additional or selective scheme, Article 4 and room sizes have to be checked "
                "before this can proceed. As at the last review (7 December 2026).",
            ))
            missing.append("HMO licence status (mandatory, additional and selective)")
    if strategy == "hmo" and signals.get("article_4") is True:
        flags.append(_flag(
            "permission_legality",
            "deal_killer",
            "The analysis records an Article 4 direction. A C3 to C4 HMO conversion needs "
            "planning permission. Confirm the current use class and any occupancy cap in writing.",
        ))
    lease_years = signals.get("lease_years")
    if isinstance(lease_years, (int, float)) and lease_years < 99:
        flags.append(_flag(
            "permission_legality",
            "deal_killer",
            f"Lease length on the record is {lease_years:g} years. Metalyzi treats under about "
            "99 years as a problem lease: extension cost and lender limits can kill the deal.",
        ))
    tenure = str(signals.get("tenure") or "").lower().replace("_", " ")
    if tenure.startswith("leasehold") and lease_years is None:
        missing.append("lease length (years remaining)")

    # 2. Stale-law risk
    stale_hit = _scan_stale(blob)
    if stale_hit:
        flags.append(_flag(
            "stale_law",
            "deal_killer",
            f"The record or question uses “{stale_hit}”. From 1 May 2026 new and existing private "
            "tenancies in England are periodic assured tenancies: fixed-term ASTs and section 21 "
            "no longer exist, and multiple dwellings relief is abolished. As at the last review "
            "(7 December 2026). Please take advice from a qualified solicitor if this is about possession.",
        ))

    # 3. 75% refinance test
    if strategy == "brrrr":
        end_value = signals.get("end_value")
        total_cost = signals.get("total_cost")
        if end_value is None or total_cost is None:
            missing.append("refinance inputs (end value, purchase, refurb, stamp duty and legal fees)")
        elif 0.75 * float(end_value) + 0.5 < float(total_cost):
            shortfall = float(total_cost) - 0.75 * float(end_value)
            flags.append(_flag(
                "refinance_75",
                "deal_killer",
                f"75% of the end value ({_money(float(end_value))}) is {_money(0.75 * float(end_value))}, "
                f"which does not cover total cost {_money(float(total_cost))}. "
                f"About {_money(shortfall)} would stay in the deal. "
                "A lender's valuer, not this end value, sets the loan.",
            ))

    # 4. Cash flow
    cashflow = engine.get("cashflow_monthly")
    if cashflow is None and deal is not None:
        missing.append("monthly cash flow (engine)")
    elif isinstance(cashflow, (int, float)):
        if cashflow <= 0:
            flags.append(_flag(
                "cashflow",
                "deal_killer",
                f"Engine monthly cash flow is {_money(float(cashflow))}. "
                "Negative cash flow is a deal-killer on these figures.",
            ))
        elif cashflow < NEAR_ZERO_CASHFLOW_GBP:
            flags.append(_flag(
                "cashflow",
                "deal_killer",
                f"Engine monthly cash flow is {_money(float(cashflow))}, which is near zero "
                f"(under £{NEAR_ZERO_CASHFLOW_GBP} a month) and would not survive a void.",
            ))

    # 5. ROI
    roi = engine.get("roi")
    if roi is None and deal is not None:
        missing.append("ROI / cash-on-cash (engine)")
    elif isinstance(roi, (int, float)) and float(roi) < 900 and float(roi) < ROI_TARGET_PERCENT:
        flags.append(_flag(
            "roi",
            "warning",
            f"Engine cash-on-cash ROI is {float(roi):.1f}%, below the {ROI_TARGET_PERCENT:.0f}% "
            "Metalyzi screening target for a buy-to-let style deal.",
        ))

    # 6. Valuation
    comp_count = signals.get("comparable_count")
    if isinstance(comp_count, int) and comp_count < 3:
        flags.append(_flag(
            "valuation",
            "warning",
            f"Only {comp_count} comparable(s) are on the record. Value needs at least 3 sold, "
            "like-for-like comparables. Metalyzi does not supply comparables.",
        ))
    market = signals.get("market_value")
    price = signals.get("price")
    if isinstance(market, (int, float)) and isinstance(price, (int, float)) and float(market) > 0:
        bmv = (float(market) - float(price)) / float(market) * 100
        if bmv < 5:
            flags.append(_flag(
                "valuation",
                "warning",
                f"Price {_money(float(price))} against market value {_money(float(market))} "
                f"is about {bmv:.0f}% below market, against a screening target of about "
                f"{BMV_TARGET_PERCENT:.0f}%.",
            ))

    # 7. Demand
    ratio = signals.get("demand_ratio")
    if isinstance(ratio, (int, float)) and float(ratio) > 3:
        flags.append(_flag(
            "demand",
            "warning",
            f"Rental demand ratio on the record is {float(ratio):.1f} to 1. "
            "Above 3 to 1 is weak demand; spreadsheet numbers do not rescue it.",
        ))

    # 8. Missing engine headlines
    engine_gaps = []
    for key, label in (
        ("sdlt", "SDLT (engine)"),
        ("yield", "gross yield (engine)"),
        ("score", "deal score (engine)"),
    ):
        if deal is not None and engine.get(key) is None:
            engine_gaps.append(label)
    # cashflow and roi already added above when missing
    engine_gaps.extend(
        item for item in missing
        if item.startswith("monthly cash flow") or item.startswith("ROI")
    )
    if engine_gaps:
        for label in engine_gaps:
            if label not in missing:
                missing.append(label)
        flags.append(_flag(
            "missing_data",
            "warning",
            "These engine figures are not on the analysis, so a verdict would be a guess: "
            + "; ".join(dict.fromkeys(engine_gaps))
            + ". Re-run the deal in Metalyzi or paste the figures.",
        ))

    # De-duplicate missing strings, keep order.
    deduped_missing: list[str] = []
    for item in missing:
        if item not in deduped_missing:
            deduped_missing.append(item)

    # Permission may have been appended twice (licence + article 4). Merge them.
    return merge_flags(flags, []), deduped_missing
