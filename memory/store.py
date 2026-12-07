"""memory_items persistence.

Tests and local runs without Supabase use the in-memory store. Production
uses the service role. Callers still pass user_id for user-scoped reads.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

import requests

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_memory: "MemoryItemStore | None" = None

PLATFORM_KINDS = {
    "market_price", "rental_trend", "rate_signal", "article4_signal",
    "area_intelligence", "deal_pattern", "benchmark",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _testing() -> bool:
    if os.environ.get("MEMORY_FORCE_MEMORY") == "1":
        return True
    return os.environ.get("FLASK_ENV", "").lower() in {"testing", "test"}


def _supabase_config() -> tuple[str, str]:
    url = (os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or "").rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_KEY")
        or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or ""
    )
    return url, key


class MemoryItemStore:
    def __init__(self) -> None:
        self.rows: dict[tuple, dict] = {}

    def upsert(self, items: list[dict]) -> list[dict]:
        saved = []
        for item in items:
            scope = item["scope"]
            subject = str(item["subject_id"])
            kind = item["kind"]
            key = item["key"]
            slot = (scope, subject, kind, key)
            existing = self.rows.get(slot)
            now = _now()
            row = {
                "id": existing["id"] if existing else str(uuid.uuid4()),
                "scope": scope,
                "subject_id": subject,
                "user_id": item.get("user_id"),
                "kind": kind,
                "key": key,
                "content": item.get("content") if isinstance(item.get("content"), (dict, list)) else {},
                "summary": item.get("summary"),
                "source": item.get("source") or "engine",
                "confidence": item.get("confidence"),
                "methodology_version": item.get("methodology_version"),
                "created_at": existing["created_at"] if existing else now,
                "updated_at": now,
                "expires_at": item.get("expires_at"),
            }
            self.rows[slot] = row
            saved.append(dict(row))
        return saved

    def get(self, scope: str, subject_id: str, kind: str | None = None, user_id: str | None = None) -> list[dict]:
        rows = []
        for row in self.rows.values():
            if row["scope"] != scope or str(row["subject_id"]) != str(subject_id):
                continue
            if kind and row["kind"] != kind:
                continue
            if user_id is not None and str(row.get("user_id") or "") != str(user_id):
                continue
            rows.append(dict(row))
        rows.sort(key=lambda row: row.get("updated_at") or "", reverse=True)
        return rows

    def platform_context(self, district: str | None, strategy: str | None = None) -> list[dict]:
        subjects = {"global"}
        if district:
            subjects.add(str(district))
        rows = [
            dict(row) for row in self.rows.values()
            if row["scope"] == "platform" and row["subject_id"] in subjects and row["kind"] in PLATFORM_KINDS
        ]
        if strategy:
            matched = [row for row in rows if strategy in str((row.get("content") or {}).get("strategy") or "")]
            if matched:
                return matched
        return rows


class SupabaseMemoryStore:
    def __init__(self, url: str, key: str) -> None:
        self.url = url.rstrip("/")
        self.key = key

    def _headers(self, prefer: str | None = None) -> dict[str, str]:
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer
        return headers

    def _request(self, method: str, params: dict | None = None, body: Any = None, prefer: str | None = None):
        response = requests.request(
            method,
            f"{self.url}/rest/v1/memory_items",
            params=params,
            json=body,
            headers=self._headers(prefer),
            timeout=12,
        )
        if response.status_code >= 400:
            logger.warning("memory store %s failed: %s", method, response.status_code)
            raise RuntimeError(f"memory store failed ({response.status_code})")
        if not response.content:
            return []
        return response.json()

    def upsert(self, items: list[dict]) -> list[dict]:
        payload = []
        for item in items:
            payload.append({
                "scope": item["scope"],
                "subject_id": str(item["subject_id"]),
                "user_id": item.get("user_id"),
                "kind": item["kind"],
                "key": item["key"],
                "content": item.get("content") or {},
                "summary": item.get("summary"),
                "source": item.get("source") or "engine",
                "confidence": item.get("confidence"),
                "methodology_version": item.get("methodology_version"),
                "expires_at": item.get("expires_at"),
                "updated_at": _now(),
            })
        return self._request(
            "POST",
            params={"on_conflict": "scope,subject_id,kind,key"},
            body=payload,
            prefer="resolution=merge-duplicates,return=representation",
        ) or []

    def get(self, scope: str, subject_id: str, kind: str | None = None, user_id: str | None = None) -> list[dict]:
        params = {
            "scope": f"eq.{scope}",
            "subject_id": f"eq.{subject_id}",
            "select": "*",
            "order": "updated_at.desc",
        }
        if kind:
            params["kind"] = f"eq.{kind}"
        if user_id is not None:
            params["user_id"] = f"eq.{user_id}"
        rows = self._request("GET", params=params)
        return rows if isinstance(rows, list) else []

    def platform_context(self, district: str | None, strategy: str | None = None) -> list[dict]:
        subjects = ["global"]
        if district:
            subjects.append(str(district))
        quoted = ",".join(subjects)
        params = {
            "scope": "eq.platform",
            "subject_id": f"in.({quoted})",
            "select": "*",
            "order": "updated_at.desc",
            "limit": "40",
        }
        rows = self._request("GET", params=params)
        return rows if isinstance(rows, list) else []


def memory_store() -> MemoryItemStore:
    global _memory
    with _lock:
        if _memory is None:
            _memory = MemoryItemStore()
        return _memory


def reset_memory_store() -> MemoryItemStore:
    global _memory
    with _lock:
        _memory = MemoryItemStore()
        return _memory


def get_memory_store():
    if _testing():
        return memory_store()
    url, key = _supabase_config()
    if url and key:
        return SupabaseMemoryStore(url, key)
    return memory_store()
