"""Strategy tags shared by retrieval and deal loading.

Tags match ``strategy_tags`` in advisor/knowledge/knowledge.json.
"""

from __future__ import annotations

import re

KNOWN_TAGS = (
    "btl",
    "hmo",
    "brrrr",
    "flip",
    "sa",
    "r2r",
    "lease-option",
    "development",
)

# Aliases used by the analyser (BTL/BRR/R2SA) and by free-text questions.
_ALIASES = {
    "btl": "btl",
    "buy-to-let": "btl",
    "buytolet": "btl",
    "single-let": "btl",
    "singlelet": "btl",
    "hmo": "hmo",
    "hmos": "hmo",
    "multi-let": "hmo",
    "multilet": "hmo",
    "brr": "brrrr",
    "brrr": "brrrr",
    "brrrr": "brrrr",
    "flip": "flip",
    "sa": "sa",
    "r2sa": "sa",
    "serviced-accommodation": "sa",
    "servicedaccommodation": "sa",
    "short-let": "sa",
    "shortlet": "sa",
    "airbnb": "sa",
    "r2r": "r2r",
    "rent-to-rent": "r2r",
    "renttorent": "r2r",
    "lease-option": "lease-option",
    "leaseoption": "lease-option",
    "option": "lease-option",
    "development": "development",
    "dev": "development",
    "new-build": "development",
}

_QUESTION_PHRASES = (
    ("rent to rent", "r2r"),
    ("rent-to-rent", "r2r"),
    ("lease option", "lease-option"),
    ("purchase option", "lease-option"),
    ("serviced accommodation", "sa"),
    ("short let", "sa"),
    ("short-let", "sa"),
    ("buy to let", "btl"),
    ("buy-to-let", "btl"),
    ("hmo", "hmo"),
    ("brrrr", "brrrr"),
    ("brrr", "brrrr"),
    ("flip", "flip"),
    ("airbnb", "sa"),
    ("development", "development"),
    ("refurb and refinance", "brrrr"),
    ("refinance", "brrrr"),
)


def normalise_strategy(raw: object) -> str | None:
    """Map a deal-type label to one knowledge tag, or None when it is unknown."""
    if raw is None:
        return None
    token = str(raw).strip().lower().replace("_", "-")
    token = re.sub(r"\s+", "-", token)
    if not token:
        return None
    mapped = _ALIASES.get(token) or _ALIASES.get(token.replace("-", ""))
    return mapped


def strategies_from_question(question: str, explicit: list[str] | None = None) -> list[str]:
    """Union of deal tags and tags implied by the question. Order is stable."""
    found: list[str] = []
    for tag in explicit or []:
        mapped = normalise_strategy(tag) or (tag if tag in KNOWN_TAGS else None)
        if mapped and mapped not in found:
            found.append(mapped)
    text = (question or "").lower()
    for phrase, tag in _QUESTION_PHRASES:
        if phrase in text and tag not in found:
            found.append(tag)
    return found
