"""Canonical disclaimer. The policy file requires this substance on every assessment."""

from __future__ import annotations

DISCLAIMER = (
    "This is general information based on the deal data in Metalyzi, "
    "not financial, legal or tax advice. For anything that depends on law, "
    "tax, lending or contracts, speak to a qualified solicitor, tax adviser "
    "or mortgage broker."
)

_MARKER = "not financial, legal or tax advice"


def ensure_disclaimer(text: str) -> str:
    """Append the disclaimer when the reply does not already carry its substance."""
    body = (text or "").strip()
    if _MARKER in body.lower():
        return body
    if not body:
        return DISCLAIMER
    return f"{body}\n\n{DISCLAIMER}"
