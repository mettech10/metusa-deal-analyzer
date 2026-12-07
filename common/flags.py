"""Environment flags for the additive v1 surface. Defaults match the shared contract."""

from __future__ import annotations

import os

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    value = str(raw).strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return default


def engine_enabled() -> bool:
    return _flag("ENGINE_V1_ENABLED", True)


def marketplace_enabled() -> bool:
    return _flag("MARKETPLACE_ENABLED", False)


def comps_widen_radius() -> bool:
    return _flag("COMPS_WIDEN_RADIUS", False)


def disclaimer() -> dict:
    status = (os.environ.get("MARKETPLACE_DISCLAIMER_STATUS") or "pending_legal").strip()
    if status not in {"pending_legal", "approved"}:
        status = "pending_legal"
    text = os.environ.get("MARKETPLACE_DISCLAIMER_TEXT")
    text = text.strip() if isinstance(text, str) and text.strip() else None
    return {"status": status, "text": text}
