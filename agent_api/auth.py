"""
Resolve the caller of an agent endpoint.

Accepted credentials (first match wins):

* ``Authorization: Bearer mlz_live_...``  — Metalyzi agent API key
* ``X-API-Key: mlz_live_...``             — same key, for clients that cannot
                                            set Authorization
* ``Authorization: Bearer <supabase JWT>`` — a signed-in user's session token
                                            (used by the web app; also lets a
                                            user mint their first key)
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import requests
from flask import request

from agent_api import keys as key_mod

_CACHE_TTL_SECONDS = 60
_TOUCH_INTERVAL_SECONDS = 600

_cache_lock = threading.Lock()
# key_hash -> (expires_at_monotonic, row)
_key_cache: dict[str, tuple[float, dict]] = {}


@dataclass(frozen=True)
class Principal:
    user_id: str
    email: Optional[str]
    via: str                     # "api_key" | "session"
    key_id: Optional[str] = None

    @property
    def rate_key(self) -> str:
        return f"key:{self.key_id}" if self.key_id else f"user:{self.user_id}"


class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int = 401):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def raw_credential() -> Optional[str]:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        if token:
            return token
    api_key = (request.headers.get("X-API-Key") or "").strip()
    return api_key or None


def invalidate_key(key_id: str) -> None:
    with _cache_lock:
        for h, (_, row) in list(_key_cache.items()):
            if row.get("id") == key_id:
                _key_cache.pop(h, None)


def clear_cache() -> None:
    with _cache_lock:
        _key_cache.clear()


def _should_touch(last_used_at: Optional[str]) -> bool:
    if not last_used_at:
        return True
    try:
        then = datetime.fromisoformat(str(last_used_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    return (datetime.now(timezone.utc) - then).total_seconds() > _TOUCH_INTERVAL_SECONDS


def _principal_from_api_key(token: str) -> Principal:
    key_hash = key_mod.hash_key(token)
    now = time.monotonic()
    with _cache_lock:
        cached = _key_cache.get(key_hash)
    if cached and cached[0] > now:
        row = cached[1]
    else:
        store = key_mod.get_store()
        try:
            row = store.find_active_by_hash(key_hash)
        except requests.RequestException:
            raise AuthError(
                "auth_unavailable",
                "Could not verify API key right now. Retry shortly.",
                503,
            )
        if not row:
            raise AuthError("unauthorised", "Invalid or revoked API key")
        if _should_touch(row.get("last_used_at")):
            store.touch(row["id"])
            row = {**row, "last_used_at": datetime.now(timezone.utc).isoformat()}
        with _cache_lock:
            _key_cache[key_hash] = (now + _CACHE_TTL_SECONDS, row)
    return Principal(
        user_id=row["user_id"],
        email=row.get("user_email"),
        via="api_key",
        key_id=row["id"],
    )


def _principal_from_session(token: str) -> Principal:
    # Imported lazily so this module has no import-time dependency on the
    # deals module (and tests can monkeypatch the function).
    import deals_api

    user = deals_api.fetch_supabase_user(token)
    if not user:
        raise AuthError("unauthorised", "Invalid or expired access token")
    return Principal(user_id=user["id"], email=user.get("email"), via="session")


def authenticate(allow_api_key: bool = True, allow_session: bool = True) -> Principal:
    token = raw_credential()
    if not token:
        raise AuthError(
            "unauthorised",
            "Send your Metalyzi API key as 'Authorization: Bearer mlz_live_...' "
            "(create one at https://metalyzi.co.uk/settings/api-keys).",
        )
    if key_mod.looks_like_api_key(token):
        if not allow_api_key:
            raise AuthError(
                "forbidden",
                "API keys cannot manage API keys. Sign in to Metalyzi to do this.",
                403,
            )
        return _principal_from_api_key(token)
    if not allow_session:
        raise AuthError("unauthorised", "A Metalyzi API key is required")
    return _principal_from_session(token)
