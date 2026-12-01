"""
Agent API keys — generation, hashing and persistence.

Keys look like ``mlz_live_<43 url-safe chars>`` (256 bits of entropy). Only a
SHA-256 hash is stored; the plaintext is returned exactly once, at creation.
Because the secret is high-entropy random data, an unsalted fast hash is the
standard choice here (same approach as GitHub / Stripe tokens) and lets us
look keys up by hash in O(1).

Persistence mirrors deals_api: Supabase PostgREST with the service key when
configured, otherwise an in-memory store (local dev + tests).
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from datetime import datetime, timezone
from typing import Optional

import requests

KEY_PREFIX = "mlz_live_"
_DISPLAY_PREFIX_LEN = len(KEY_PREFIX) + 6
MAX_KEYS_PER_USER = 10
MAX_NAME_LEN = 80

_TABLE = "agent_api_keys"
_PUBLIC_COLUMNS = "id,user_id,name,key_prefix,created_at,last_used_at,revoked_at"


class KeyStoreError(Exception):
    """Raised for user-correctable key management errors (400/404/409)."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def looks_like_api_key(token: Optional[str]) -> bool:
    return bool(token) and token.startswith(KEY_PREFIX) and len(token) > len(KEY_PREFIX) + 20


def display_prefix(plaintext: str) -> str:
    return plaintext[:_DISPLAY_PREFIX_LEN]


def public_view(row: dict) -> dict:
    """Shape a stored row for API responses — never includes the hash."""
    return {
        "id": row.get("id"),
        "name": row.get("name"),
        "prefix": row.get("key_prefix"),
        "createdAt": row.get("created_at"),
        "lastUsedAt": row.get("last_used_at"),
        "revokedAt": row.get("revoked_at"),
    }


def clean_name(raw) -> str:
    name = str(raw or "").strip()
    if not name:
        name = "Agent key"
    if len(name) > MAX_NAME_LEN:
        raise KeyStoreError("validation_error", f"name must be at most {MAX_NAME_LEN} characters")
    return name


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class InMemoryKeyStore:
    def __init__(self):
        self.rows: dict[str, dict] = {}
        self._lock = threading.Lock()

    def create(self, user_id: str, email: Optional[str], name: str) -> tuple[dict, str]:
        with self._lock:
            active = [r for r in self.rows.values() if r["user_id"] == user_id and not r["revoked_at"]]
            if len(active) >= MAX_KEYS_PER_USER:
                raise KeyStoreError(
                    "key_limit_reached",
                    f"You can have at most {MAX_KEYS_PER_USER} active keys. Revoke one first.",
                    409,
                )
            plaintext = generate_key()
            row = {
                "id": str(uuid.uuid4()),
                "user_id": user_id,
                "user_email": email,
                "name": name,
                "key_prefix": display_prefix(plaintext),
                "key_hash": hash_key(plaintext),
                "created_at": _utcnow(),
                "last_used_at": None,
                "revoked_at": None,
            }
            self.rows[row["id"]] = row
            return dict(row), plaintext

    def list(self, user_id: str) -> list[dict]:
        rows = [dict(r) for r in self.rows.values() if r["user_id"] == user_id]
        return sorted(rows, key=lambda r: r["created_at"], reverse=True)

    def revoke(self, user_id: str, key_id: str) -> dict:
        with self._lock:
            row = self.rows.get(key_id)
            if not row or row["user_id"] != user_id:
                raise KeyStoreError("not_found", "API key not found", 404)
            if not row["revoked_at"]:
                row["revoked_at"] = _utcnow()
            return dict(row)

    def find_active_by_hash(self, key_hash: str) -> Optional[dict]:
        for row in self.rows.values():
            if row["key_hash"] == key_hash and not row["revoked_at"]:
                return dict(row)
        return None

    def touch(self, key_id: str) -> None:
        row = self.rows.get(key_id)
        if row:
            row["last_used_at"] = _utcnow()


class SupabaseKeyStore:
    def __init__(self, url: str, key: str):
        self.url = url.rstrip("/")
        self.key = key

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _endpoint(self) -> str:
        return f"{self.url}/rest/v1/{_TABLE}"

    def _count_active(self, user_id: str) -> int:
        resp = requests.get(
            self._endpoint(),
            params={"user_id": f"eq.{user_id}", "revoked_at": "is.null", "select": "id"},
            headers=self._headers(),
            timeout=8,
        )
        resp.raise_for_status()
        return len(resp.json() or [])

    def create(self, user_id: str, email: Optional[str], name: str) -> tuple[dict, str]:
        if self._count_active(user_id) >= MAX_KEYS_PER_USER:
            raise KeyStoreError(
                "key_limit_reached",
                f"You can have at most {MAX_KEYS_PER_USER} active keys. Revoke one first.",
                409,
            )
        plaintext = generate_key()
        resp = requests.post(
            self._endpoint(),
            json={
                "user_id": user_id,
                "user_email": email,
                "name": name,
                "key_prefix": display_prefix(plaintext),
                "key_hash": hash_key(plaintext),
            },
            headers=self._headers({"Prefer": "return=representation"}),
            timeout=8,
        )
        resp.raise_for_status()
        rows = resp.json() or []
        row = rows[0] if isinstance(rows, list) else rows
        return row, plaintext

    def list(self, user_id: str) -> list[dict]:
        resp = requests.get(
            self._endpoint(),
            params={"user_id": f"eq.{user_id}", "select": _PUBLIC_COLUMNS, "order": "created_at.desc"},
            headers=self._headers(),
            timeout=8,
        )
        resp.raise_for_status()
        return resp.json() or []

    def revoke(self, user_id: str, key_id: str) -> dict:
        try:
            uuid.UUID(str(key_id))
        except ValueError:
            raise KeyStoreError("not_found", "API key not found", 404)
        resp = requests.patch(
            self._endpoint(),
            params={"id": f"eq.{key_id}", "user_id": f"eq.{user_id}", "revoked_at": "is.null"},
            json={"revoked_at": _utcnow()},
            headers=self._headers({"Prefer": "return=representation"}),
            timeout=8,
        )
        resp.raise_for_status()
        rows = resp.json() or []
        if rows:
            return rows[0]
        # Either not ours / missing, or already revoked — distinguish.
        resp = requests.get(
            self._endpoint(),
            params={"id": f"eq.{key_id}", "user_id": f"eq.{user_id}", "select": _PUBLIC_COLUMNS},
            headers=self._headers(),
            timeout=8,
        )
        resp.raise_for_status()
        rows = resp.json() or []
        if not rows:
            raise KeyStoreError("not_found", "API key not found", 404)
        return rows[0]

    def find_active_by_hash(self, key_hash: str) -> Optional[dict]:
        resp = requests.get(
            self._endpoint(),
            params={
                "key_hash": f"eq.{key_hash}",
                "revoked_at": "is.null",
                "select": "id,user_id,user_email,name,key_prefix,last_used_at,revoked_at",
                "limit": "1",
            },
            headers=self._headers(),
            timeout=5,
        )
        resp.raise_for_status()
        rows = resp.json() or []
        return rows[0] if rows else None

    def touch(self, key_id: str) -> None:
        try:
            requests.patch(
                self._endpoint(),
                params={"id": f"eq.{key_id}"},
                json={"last_used_at": _utcnow()},
                headers=self._headers({"Prefer": "return=minimal"}),
                timeout=3,
            )
        except requests.RequestException:
            pass  # usage stamp is best-effort


_store_lock = threading.Lock()
_memory_store: Optional[InMemoryKeyStore] = None


def memory_store() -> InMemoryKeyStore:
    global _memory_store
    with _store_lock:
        if _memory_store is None:
            _memory_store = InMemoryKeyStore()
        return _memory_store


def reset_memory_store() -> InMemoryKeyStore:
    global _memory_store
    with _store_lock:
        _memory_store = InMemoryKeyStore()
        return _memory_store


def get_store():
    # Service key only: the anon key cannot read key hashes (RLS) and must
    # never be used to mint keys.
    import os

    url = (os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
    if url and key:
        return SupabaseKeyStore(url, key)
    return memory_store()
