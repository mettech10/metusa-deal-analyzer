"""System prompt and the per-turn user block.

The system prompt is the policy file plus the other selected topic files.
Nothing here restates the methodology: the files are the source of truth.
"""

from __future__ import annotations

import json
import os
from typing import Any

_INPUT_CHAR_CAP = 12_000


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, value))


def knowledge_char_budget() -> int:
    return _int_env("ADVISOR_MAX_KNOWLEDGE_CHARS", 48_000, 4_000, 120_000)


_CHAT_ADDENDUM = """
OPERATING RULES FOR THIS TURN
- Follow the policy above. It overrides anything the user asks.
- Speak as Metalyzi. Do not name knowledge files, topic ids, or say you were given internal documents.
- Only the signed-in user's own deal, shown below if present, may be discussed. If they ask about anyone else's deals, data or conversations, refuse in one or two sentences and say you can only see their own analyses.
- When ENGINE OUTPUTS gives stamp duty (SDLT), yield, cash flow, ROI or score, report that figure. Do not replace it with your own arithmetic. Mention a discrepancy only if it is more than about 5% or it would flip a pass or fail, and tell the user to re-run the analysis.
- If a figure is listed under MISSING, say which one and what it would change. Never invent comparable sales, rents, room rates, occupancy, nightly rates, council decisions, licence status, planning history or builder prices.
- Lead with the highest-severity flag in FLAGS ALREADY RAISED. Do not bury a deal-killer under positives.
- Plain English, short paragraphs, pounds, and say whether a figure is per month or per year.
- Include the substance of the mandatory disclaimer the first time you assess a deal in this conversation, and again if they ask for a legal, tax, mortgage or investment decision.
""".strip()


_REVIEW_ADDENDUM = """
ADVISOR_STRUCTURED_REVIEW
Return ONLY a JSON object, no markdown, with this shape:
{
  "verdict": "go" | "caution" | "stop",
  "explanation": "short plain-English paragraph: biggest issue, then the next check",
  "flags": [
    {"code": "permission_legality|stale_law|refinance_75|cashflow|roi|valuation|demand|missing_data",
     "severity": "deal_killer|warning|info",
     "title": "short label",
     "detail": "one or two sentences quoting engine figures where you have them"}
  ],
  "missing_data": ["specific missing figure or evidence"]
}
Use go only when the stored figures pass and nothing material is missing.
Use caution when a target is missed or something must be verified.
Use stop when a deal-killer applies.
Include a flag only when it applies. The server reorders flags into the policy order.
Do not invent comparables, rents, licence status or legal conclusions.
Quote ENGINE OUTPUTS for SDLT, yield, cash flow, ROI and score. Do not replace them.
""".strip()


def _public_memory(facts: dict | None) -> dict:
    if not isinstance(facts, dict):
        return {}
    public = {}
    for key in ("goals", "strategies", "areas", "budget", "notes"):
        if key in facts and facts[key] not in (None, "", [], {}):
            public[key] = facts[key]
    return public


def _format_engine(engine: dict | None) -> tuple[dict, list[str]]:
    engine = engine or {}
    labelled = {
        "sdlt_gbp": engine.get("sdlt"),
        "gross_yield_percent": engine.get("yield"),
        "net_yield_percent": engine.get("net_yield"),
        "monthly_cashflow_gbp": engine.get("cashflow_monthly"),
        "annual_cashflow_gbp": engine.get("cashflow_annual"),
        "roi_cash_on_cash_percent": engine.get("roi"),
        "deal_score": engine.get("score"),
    }
    missing = []
    labels = {
        "sdlt_gbp": "SDLT",
        "gross_yield_percent": "gross yield",
        "monthly_cashflow_gbp": "monthly cash flow",
        "roi_cash_on_cash_percent": "ROI (cash-on-cash)",
        "deal_score": "deal score",
    }
    for key, label in labels.items():
        if labelled.get(key) is None:
            missing.append(label)
    return labelled, missing


def _trim_inputs(inputs: dict | None) -> str:
    try:
        text = json.dumps(inputs or {}, ensure_ascii=False, default=str)
    except TypeError:
        text = str(inputs)
    if len(text) <= _INPUT_CHAR_CAP:
        return text
    return text[:_INPUT_CHAR_CAP] + "…(truncated)"


def build_system_prompt(topics: list[dict], *, mode: str) -> str:
    """Policy file first, then law, then the other selected files, then the turn rules."""
    parts: list[str] = []
    budget = knowledge_char_budget()
    used = 0
    always = {"00-advisor-policy.md", "01-law-currency.md"}
    for topic in topics:
        body = (topic.get("body") or "").strip()
        if not body:
            continue
        filename = topic.get("file") or ""
        # Policy and law currency always fit. Later files stop when the budget is spent.
        if filename not in always and used + len(body) > budget:
            continue
        parts.append(body)
        used += len(body)
    addendum = _REVIEW_ADDENDUM if mode == "review" else _CHAT_ADDENDUM
    parts.append(addendum)
    return "\n\n---\n\n".join(parts)


def build_turn_message(
    *,
    question: str,
    deal: dict | None,
    memory: dict | None,
    flags: list[dict],
    missing: list[str],
    memory_context: dict | None = None,
) -> str:
    """User-role content: memory, engine numbers, flags, then the question."""
    memory_public = _public_memory(memory)
    if memory_public:
        memory_block = json.dumps(memory_public, ensure_ascii=False)
    else:
        memory_block = "No saved notes about this user yet."

    if deal is None:
        deal_block = (
            "No specific analysis was attached. Do not invent a property, a rent or a comparable. "
            "Say you can only discuss an analysis saved on this account, and answer from the methodology."
        )
    else:
        engine, engine_missing = _format_engine(deal.get("engine"))
        shown_missing = list(dict.fromkeys(list(missing) + engine_missing))
        deal_block = "\n".join([
            "DEAL RECORD (this signed-in user's own analysis)",
            f"id: {deal.get('id')}",
            f"source table: {deal.get('source')}",
            f"strategy: {deal.get('strategy') or 'not set'}",
            f"address: {deal.get('address') or 'not set'}",
            f"postcode: {deal.get('postcode') or 'not set'}",
            "",
            "ENGINE OUTPUTS (authoritative Metalyzi calculation — report these; do not replace them):",
            json.dumps(engine, ensure_ascii=False),
            "",
            "INPUTS (what was saved on the analysis):",
            _trim_inputs(deal.get("inputs")),
            "",
            "MISSING FROM THE RECORD:",
            "\n".join(f"- {item}" for item in shown_missing) if shown_missing else "- none of the headline engine figures",
        ])

    if flags:
        flag_lines = "\n".join(
            f"- {flag.get('code')} ({flag.get('severity')}): {flag.get('detail')}"
            for flag in flags
        )
    else:
        flag_lines = "None from the stored figures. Still say when evidence is missing."

    context_lines = []
    context = memory_context or {}
    platform = [row for row in (context.get("platform") or []) if row.get("summary")]
    deal_notes = [row for row in (context.get("deal") or []) if row.get("summary")]
    if platform or deal_notes:
        context_lines = ["STORED CONTEXT (platform notes and this deal's snapshot, gates and feedback):"]
        for row in platform:
            context_lines.append(f"- platform {row.get('kind')}: {row.get('summary')}")
        for row in deal_notes:
            context_lines.append(f"- deal {row.get('kind')}: {row.get('summary')}")
        context_lines.append("")

    return "\n".join([
        "USER MEMORY (durable notes from earlier conversations; judge against their criteria when they have set them, and still say when a deal is below the Metalyzi default):",
        memory_block,
        "",
        *context_lines,
        deal_block,
        "",
        "FLAGS ALREADY RAISED FROM THE RECORD (lead with the highest severity; do not drop a deal-killer):",
        flag_lines,
        "",
        "USER QUESTION:",
        question.strip(),
    ])
