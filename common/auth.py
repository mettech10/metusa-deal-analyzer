"""Bearer auth shared by the v1 routes. Matches the advisor and deals APIs."""

from __future__ import annotations

from flask import request

from common.http import api_error
from deals_api import fetch_supabase_user


def bearer_token() -> str | None:
    header = request.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        return token or None
    return None


def require_user():
    token = bearer_token()
    if not token:
        return None, api_error("unauthorised", "Authorization: Bearer token is required.", 401)
    user = fetch_supabase_user(token)
    if not user or not user.get("id"):
        return None, api_error("unauthorised", "The access token is invalid or has expired.", 401)
    return user, None


def optional_user():
    token = bearer_token()
    if not token:
        return None, None
    user = fetch_supabase_user(token)
    if not user or not user.get("id"):
        return None, api_error("unauthorised", "The access token is invalid or has expired.", 401)
    return user, None


def client_key() -> str:
    return request.remote_addr or "unknown"
