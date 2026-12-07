"""Feature flag for /v1/advisor/*.

Env: ADVISOR_ENABLED. Default off. Accepted true values: 1, true, yes, on.
"""

from __future__ import annotations

import os

_TRUE = {"1", "true", "yes", "on"}


def advisor_enabled() -> bool:
    raw = os.environ.get("ADVISOR_ENABLED", "false").strip().lower()
    return raw in _TRUE
