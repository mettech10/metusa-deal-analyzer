"""Constant-time check of the internal cron secret.

Unset INTERNAL_CRON_SECRET fails closed with 503. A wrong header is 401.
"""

from __future__ import annotations

import hmac
import os

from flask import request

from common.http import api_error


def check_internal_auth():
    """Return an error response, or None when the caller may proceed."""
    expected = os.environ.get("INTERNAL_CRON_SECRET") or ""
    if not expected.strip():
        return api_error(
            "internal_auth_unconfigured",
            "Internal routes are not configured.",
            503,
        )
    provided = request.headers.get("X-Cron-Secret") or ""
    try:
        ok = hmac.compare_digest(provided, expected)
    except (TypeError, ValueError):
        ok = False
    if not ok:
        return api_error("unauthorised", "The cron secret is not valid.", 401)
    return None
