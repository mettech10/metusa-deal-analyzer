"""Advisor calls go through the same gateway as the AI deal score.

Provider, API key and default model stay on ``AI_PROVIDER``, ``ANTHROPIC_API_KEY``
and ``AI_MODEL`` / ``ANTHROPIC_MODEL``. ``ADVISOR_MODEL`` overrides the model
for advisor calls only.
"""

from __future__ import annotations

import os

from ai_gateway import ai_gateway


def resolve_model() -> str | None:
    explicit = (os.environ.get("ADVISOR_MODEL") or "").strip()
    return explicit or None


def complete(
    *,
    messages: list[dict],
    system: str | None,
    max_tokens: int,
    temperature: float = 0.2,
    timeout: float = 60,
    purpose: str = "chat",
) -> dict:
    """Return the gateway dict. ``purpose`` is for callers and tests; it is not sent to the provider."""
    del purpose  # not a provider parameter
    return ai_gateway.complete(
        messages=messages,
        system=system,
        max_tokens=max_tokens,
        model=resolve_model(),
        temperature=temperature,
        timeout=timeout,
    )
