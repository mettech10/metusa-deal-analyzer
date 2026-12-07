"""Per-user daily caps, using the same subscriptions check as /ai-analyze.

``app.check_subscription`` is the existing gate (active row in ``subscriptions``,
fail-open when Supabase is down or unset). The advisor then reads ``plan_id``
to choose a cap. Free is a small daily allowance. Pro, and any other active
plan we cannot name, gets a higher one.

In tests (``FLASK_ENV=testing`` or ``ADVISOR_FORCE_MEMORY=1``) the plan comes
from ``ADVISOR_FORCE_PLAN`` and defaults to free, so the suite does not inherit
the fail-open path.
"""

from __future__ import annotations

import os
import re

import requests

_PLAN_ORDER = ("free", "pay_per_deal", "starter", "pro", "unlimited")

_DEFAULT_LIMITS = {
    "free": 8,
    "pay_per_deal": 15,
    "starter": 40,
    "pro": 120,
    "unlimited": 400,
}

_EMAIL_OK = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _testing() -> bool:
    if os.environ.get("ADVISOR_FORCE_MEMORY") == "1":
        return True
    return os.environ.get("FLASK_ENV", "").lower() in {"testing", "test"}


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(1, min(value, 10_000))


def daily_limit(plan: str) -> int:
    key = plan if plan in _DEFAULT_LIMITS else "free"
    env_name = "ADVISOR_DAILY_LIMIT_" + key.upper()
    return _int_env(env_name, _DEFAULT_LIMITS[key])


def classify_plan_id(plan_id: str | None) -> str:
    token = (plan_id or "").strip().lower().replace(" ", "").replace("-", "_")
    if not token:
        return "pro"
    if "unlimited" in token:
        return "unlimited"
    if "starter" in token:
        return "starter"
    if "pay_per_deal" in token or "payperdeal" in token or "per_deal" in token:
        return "pay_per_deal"
    if "pro" in token:
        return "pro"
    return "pro"


def _supabase_config() -> tuple[str, str]:
    url = (
        os.environ.get("SUPABASE_URL")
        or os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
        or ""
    ).rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_KEY")
        or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_ANON_KEY")
        or os.environ.get("NEXT_PUBLIC_SUPABASE_ANON_KEY")
        or ""
    )
    return url, key


def _lookup_plan_id(email: str) -> str | None:
    url, key = _supabase_config()
    if not url or not key or not _EMAIL_OK.match(email):
        return None
    try:
        response = requests.get(
            f"{url}/rest/v1/subscriptions",
            params={
                "email": f"eq.{email}",
                "status": "eq.active",
                "select": "plan_id,status",
                "limit": "5",
            },
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
            },
            timeout=5,
        )
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        rows = response.json()
    except ValueError:
        return None
    if not isinstance(rows, list) or not rows:
        return None
    # Prefer the highest tier when several active rows exist.
    best = "free"
    best_rank = -1
    explicit = False
    for row in rows:
        plan_id = row.get("plan_id")
        if not plan_id:
            continue
        classified = classify_plan_id(str(plan_id))
        explicit = True
        rank = _PLAN_ORDER.index(classified)
        if rank > best_rank:
            best = classified
            best_rank = rank
    if not explicit:
        return None
    return best


def resolve_plan(user: dict) -> str:
    """Return free / pay_per_deal / starter / pro / unlimited."""
    if _testing():
        forced = os.environ.get("ADVISOR_FORCE_PLAN", "free").strip().lower()
        return forced if forced in _DEFAULT_LIMITS else "free"

    email = str((user or {}).get("email") or "").strip().lower()
    if not email:
        return "free"

    # Lazy import: app imports the advisor blueprint while it is loading.
    from app import check_subscription

    try:
        active = bool(check_subscription(email))
    except Exception:
        active = False
    if not active:
        return "free"
    named = _lookup_plan_id(email)
    if named:
        return named
    # Active subscription (or the legacy fail-open path) with no plan name.
    return "pro"
