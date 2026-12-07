"""Chat and structured review. The model is asked; the server owns order, ownership and the disclaimer."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from advisor.context import is_uuid, load_user_deal, memory_context_for
from advisor.disclaimer import DISCLAIMER, ensure_disclaimer
from advisor.errors import (
    AdvisorUnavailable,
    NotFoundError,
    RateLimitError,
    StoreUnavailable,
    ValidationError,
)
from advisor.flags import (
    detect_flags,
    merge_flags,
    normalise_model_flags,
    verdict_from_flags,
    verdict_label,
)
from advisor import llm
from advisor.plans import daily_limit, resolve_plan
from advisor.prompts import build_system_prompt, build_turn_message
from advisor.retrieval import select_topics
from advisor.store import get_store
from advisor.strategies import normalise_strategy, strategies_from_question

logger = logging.getLogger(__name__)

_MAX_MESSAGE = 4_000
_HISTORY = 10


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _public_conversation(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "deal_id": row.get("deal_id"),
        "deal_source": row.get("deal_source"),
        "title": row.get("title"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _public_message(row: dict) -> dict:
    flags = row.get("flags") or []
    if isinstance(flags, str):
        try:
            flags = json.loads(flags)
        except json.JSONDecodeError:
            flags = []
    return {
        "id": row.get("id"),
        "role": row.get("role"),
        "content": row.get("content"),
        "flags": flags if isinstance(flags, list) else [],
        "created_at": row.get("created_at"),
    }


def _check_rate_limit(user: dict) -> str:
    plan = resolve_plan(user)
    limit = daily_limit(plan)
    used = get_store().usage_today(str(user["id"]))
    if used >= limit:
        raise RateLimitError(
            f"Daily Deal Advisor limit reached for the {plan} plan.",
            plan=plan,
            limit=limit,
            used=used,
        )
    return plan


def _consume(user_id: str) -> None:
    try:
        get_store().increment_usage(user_id)
    except StoreUnavailable:
        logger.warning("advisor usage counter could not be saved for %s", user_id)


def _load_deal(user_id: str, deal_id: str | None, *, required: bool = True) -> dict | None:
    if not deal_id:
        return None
    if not is_uuid(deal_id):
        if required:
            raise ValidationError("deal_id must be a UUID.")
        return None
    try:
        deal = load_user_deal(user_id, deal_id)
    except StoreUnavailable:
        raise
    if deal is None:
        if not required:
            return None
        raise NotFoundError(
            "No saved analysis with that id was found on your account. "
            "The advisor can only see your own analyses."
        )
    return deal


def _parse_json_object(text: str) -> dict | None:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict):
            return data
    return None


def _clean_list(value: Any, *, strategies: bool = False) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        if strategies:
            mapped = normalise_strategy(text)
            text = mapped or text[:80]
        else:
            text = text[:160]
        if text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= 8:
            break
    return cleaned


def merge_memory(existing: dict | None, extracted: dict | None) -> dict:
    """Fold a summariser result into durable facts. Empty categories keep the old values."""
    old = dict(existing or {})
    new = extracted or {}
    merged = {key: value for key, value in old.items() if key.startswith("_")}
    for key, as_strategy in (("goals", False), ("strategies", True), ("areas", False), ("notes", False)):
        incoming = _clean_list(new.get(key), strategies=as_strategy)
        if incoming:
            merged[key] = incoming
        else:
            merged[key] = _clean_list(old.get(key), strategies=as_strategy)
    budget = new.get("budget")
    if isinstance(budget, str) and budget.strip():
        merged["budget"] = budget.strip()[:80]
    else:
        previous = old.get("budget")
        merged["budget"] = previous.strip()[:80] if isinstance(previous, str) and previous.strip() else None
    if "_usage" in old:
        merged["_usage"] = old["_usage"]
    return merged


def _update_memory(user_id: str, user_text: str, assistant_text: str) -> None:
    store = get_store()
    try:
        existing = store.get_memory(user_id)
    except StoreUnavailable:
        logger.warning("advisor memory read failed for %s", user_id)
        return
    public = {key: existing.get(key) for key in ("goals", "strategies", "areas", "budget", "notes")}
    system = (
        "ADVISOR_MEMORY_UPDATE\n"
        "Extract durable facts this Metalyzi user has actually stated: goals, strategies, "
        "areas, budget, and short notes. Return ONLY JSON with keys goals, strategies, areas, "
        "budget, notes. Lists of short strings. budget is a string or null. "
        "Return the complete set, keeping existing facts unless this exchange contradicts them. "
        "Do not invent. Do not include other people's data."
    )
    user = (
        "Existing facts:\n"
        + json.dumps(public, ensure_ascii=False)
        + "\n\nUser:\n"
        + (user_text or "")[:2000]
        + "\n\nAdvisor:\n"
        + (assistant_text or "")[:2000]
    )
    try:
        result = llm.complete(
            messages=[{"role": "user", "content": user}],
            system=system,
            max_tokens=_int_env("ADVISOR_MEMORY_MAX_TOKENS", 300, 80, 800),
            temperature=0,
            timeout=_int_env("ADVISOR_TIMEOUT_SECONDS", 60, 10, 120),
            purpose="memory",
        )
        parsed = _parse_json_object(result.get("content") or "")
    except Exception:
        logger.warning("advisor memory summariser failed", exc_info=True)
        return
    if not isinstance(parsed, dict):
        return
    try:
        store.save_memory(user_id, merge_memory(existing, parsed))
    except StoreUnavailable:
        logger.warning("advisor memory write failed for %s", user_id)


def _history_messages(user_id: str, conversation_id: str) -> list[dict]:
    rows = get_store().list_messages(user_id, conversation_id)
    trimmed = rows[-_int_env("ADVISOR_MAX_HISTORY", _HISTORY, 2, 30):]
    messages = []
    for row in trimmed:
        role = row.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = str(row.get("content") or "").strip()
        if content:
            messages.append({"role": role, "content": content})
    return messages


def _call_model(messages: list[dict], system: str, *, max_tokens: int, purpose: str, temperature: float) -> str:
    try:
        result = llm.complete(
            messages=messages,
            system=system,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=_int_env("ADVISOR_TIMEOUT_SECONDS", 60, 10, 120),
            purpose=purpose,
        )
    except Exception as exc:
        logger.warning("advisor model call failed (%s)", purpose, exc_info=True)
        raise AdvisorUnavailable(
            "The advisor could not complete that request. Please try again."
        ) from exc
    text = (result or {}).get("content")
    if not isinstance(text, str) or not text.strip():
        raise AdvisorUnavailable("The advisor returned an empty reply. Please try again.")
    return text.strip()


def chat(user: dict, message: str, deal_id: str | None = None, conversation_id: str | None = None) -> dict:
    text = (message or "").strip().replace("\x00", "")
    if not text:
        raise ValidationError("message is required.")
    if len(text) > _MAX_MESSAGE:
        raise ValidationError(f"Message is too long (max {_MAX_MESSAGE} characters).")
    if conversation_id is not None and not is_uuid(conversation_id):
        raise ValidationError("conversation_id must be a UUID.")

    _check_rate_limit(user)
    user_id = str(user["id"])
    store = get_store()
    requested_deal_id = deal_id

    conversation = None
    if conversation_id:
        conversation = store.get_conversation(user_id, conversation_id)
        if conversation is None:
            raise NotFoundError("Conversation not found.")
        bound = conversation.get("deal_id")
        if requested_deal_id and bound and str(bound) != str(requested_deal_id):
            raise ValidationError("This conversation is tied to a different deal.")
        if not requested_deal_id and bound:
            deal_id = str(bound)

    # A deal id the client sent must belong to them. An id remembered on the
    # conversation is best-effort: if that analysis was deleted, keep chatting.
    deal = _load_deal(user_id, deal_id, required=bool(requested_deal_id))
    strategies = strategies_from_question(text, (deal or {}).get("strategy_tags") or [])
    topics = select_topics(strategies, text)
    flags, missing = detect_flags(deal, text)
    try:
        memory = store.get_memory(user_id)
    except StoreUnavailable:
        memory = {}

    system = build_system_prompt(topics, mode="chat")
    turn = build_turn_message(
        question=text,
        deal=deal,
        memory=memory,
        flags=flags,
        missing=missing,
        memory_context=memory_context_for(user_id, deal),
    )
    history = _history_messages(user_id, conversation["id"]) if conversation else []
    reply = ensure_disclaimer(_call_model(
        history + [{"role": "user", "content": turn}],
        system,
        max_tokens=_int_env("ADVISOR_MAX_TOKENS", 1000, 200, 4000),
        purpose="chat",
        temperature=0.2,
    ))

    title = text.replace("\n", " ")[:80]
    if conversation is None:
        conversation = store.create_conversation(
            user_id,
            deal.get("id") if deal else None,
            deal.get("source") if deal else None,
            title,
        )
    else:
        store.touch_conversation(
            user_id,
            conversation["id"],
            deal_id=deal.get("id") if deal else None,
            deal_source=deal.get("source") if deal else None,
        )

    store.add_message(user_id, conversation["id"], "user", text, [])
    store.add_message(user_id, conversation["id"], "assistant", reply, flags)
    _update_memory(user_id, text, reply)
    _consume(user_id)

    return {
        "conversation_id": conversation["id"],
        "reply": reply,
        "flags": flags,
        "disclaimer": DISCLAIMER,
        "deal_id": deal.get("id") if deal else (conversation.get("deal_id") or None),
        "topics": [topic.get("id") for topic in topics if topic.get("id")],
    }


def review(user: dict, deal_id: str | None) -> dict:
    if not deal_id:
        raise ValidationError("deal_id is required.")
    _check_rate_limit(user)
    user_id = str(user["id"])
    deal = _load_deal(user_id, deal_id, required=True)
    assert deal is not None
    question = "Review this saved analysis. Lead with the single biggest issue and the next check."
    strategies = strategies_from_question(question, deal.get("strategy_tags") or [])
    topics = select_topics(strategies, question)
    detected, missing = detect_flags(deal, "")
    try:
        memory = get_store().get_memory(user_id)
    except StoreUnavailable:
        memory = {}

    system = build_system_prompt(topics, mode="review")
    turn = build_turn_message(
        question=question,
        deal=deal,
        memory=memory,
        flags=detected,
        missing=missing,
        memory_context=memory_context_for(user_id, deal),
    )
    source = "model"
    try:
        raw = _call_model(
            [{"role": "user", "content": turn}],
            system,
            max_tokens=_int_env("ADVISOR_REVIEW_MAX_TOKENS", 700, 200, 2000),
            purpose="review",
            temperature=0,
        )
        parsed = _parse_json_object(raw) or {}
    except AdvisorUnavailable:
        parsed = {}
        source = "fallback"

    model_flags = normalise_model_flags(parsed.get("flags"))
    flags = merge_flags(detected, model_flags)
    model_missing = parsed.get("missing_data")
    if isinstance(model_missing, list):
        for item in model_missing:
            if isinstance(item, str) and item.strip() and item.strip() not in missing:
                missing.append(item.strip()[:200])
    verdict = verdict_from_flags(parsed.get("verdict") if isinstance(parsed.get("verdict"), str) else None, flags)
    explanation = parsed.get("explanation") if isinstance(parsed.get("explanation"), str) else ""
    if not explanation.strip():
        source = "fallback"
        if flags:
            explanation = (
                f"The main issue on the stored figures is {flags[0].get('title')}: {flags[0].get('detail')}"
            )
        else:
            explanation = "On the figures stored for this analysis, none of the deal-killer checks fired."
    explanation = ensure_disclaimer(explanation)

    _update_memory(user_id, question, explanation)
    _consume(user_id)

    return {
        "deal_id": deal["id"],
        "verdict": verdict,
        "verdict_label": verdict_label(verdict, flags),
        "flags": flags,
        "missing_data": missing,
        "explanation": explanation,
        "disclaimer": DISCLAIMER,
        "topics": [topic.get("id") for topic in topics if topic.get("id")],
        "source": source,
    }


def list_conversations(user: dict, limit: int = 50) -> dict:
    safe_limit = max(1, min(int(limit or 50), 100))
    rows = get_store().list_conversations(str(user["id"]), safe_limit)
    return {"conversations": [_public_conversation(row) for row in rows]}


def get_conversation(user: dict, conversation_id: str) -> dict:
    if not is_uuid(conversation_id):
        raise ValidationError("conversation_id must be a UUID.")
    store = get_store()
    row = store.get_conversation(str(user["id"]), conversation_id)
    if row is None:
        raise NotFoundError("Conversation not found.")
    messages = [_public_message(item) for item in store.list_messages(str(user["id"]), conversation_id)]
    payload = _public_conversation(row)
    payload["messages"] = messages
    return payload
