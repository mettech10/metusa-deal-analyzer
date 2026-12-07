"""Persistence for advisor conversations, messages and per-user memory.

Production uses Supabase (service role) and still filters every query by
``user_id``. Tests and local runs without Supabase use an in-memory store.
The service role bypasses RLS, so the filter is what keeps users apart.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import requests

logger = logging.getLogger(__name__)

from advisor.context import saved_analysis_filters, screener_deal_filters
from advisor.errors import StoreUnavailable

_lock = threading.Lock()
_memory: Optional["MemoryAdvisorStore"] = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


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


def _testing() -> bool:
    if os.environ.get("ADVISOR_FORCE_MEMORY") == "1":
        return True
    return os.environ.get("FLASK_ENV", "").lower() in {"testing", "test"}


class MemoryAdvisorStore:
    """Process-local stand-in for the three advisor tables plus deal rows."""

    def __init__(self) -> None:
        self.conversations: dict[str, dict] = {}
        self.messages: list[dict] = []
        self.memory: dict[str, dict] = {}
        self.analyses: dict[tuple[str, str], dict] = {}
        self.screener_deals: dict[tuple[str, str], dict] = {}
        self.usage: dict[str, dict] = {}
        self.marketplace_deals: dict[str, dict] = {}

    def seed_analysis(self, row: dict) -> None:
        user_id = str(row.get("user_id") or "")
        deal_id = str(row.get("id") or "")
        self.analyses[(user_id, deal_id)] = row

    def seed_screener_deal(self, row: dict) -> None:
        user_id = str(row.get("user_id") or "")
        deal_id = str(row.get("id") or "")
        self.screener_deals[(user_id, deal_id)] = row

    def get_saved_analysis(self, user_id: str, deal_id: str) -> dict | None:
        return self.analyses.get((str(user_id), str(deal_id)))

    def get_screener_deal(self, user_id: str, deal_id: str) -> dict | None:
        return self.screener_deals.get((str(user_id), str(deal_id)))

    def create_conversation(self, user_id: str, deal_id: str | None, deal_source: str | None, title: str) -> dict:
        now = _now()
        row = {
            "id": str(uuid.uuid4()),
            "user_id": str(user_id),
            "deal_id": deal_id,
            "deal_source": deal_source,
            "title": title[:120],
            "created_at": now,
            "updated_at": now,
        }
        self.conversations[row["id"]] = row
        return row

    def get_conversation(self, user_id: str, conversation_id: str) -> dict | None:
        row = self.conversations.get(conversation_id)
        if not row or str(row.get("user_id")) != str(user_id):
            return None
        return row

    def list_conversations(self, user_id: str, limit: int = 50) -> list[dict]:
        rows = [row for row in self.conversations.values() if str(row.get("user_id")) == str(user_id)]
        rows.sort(key=lambda row: row.get("updated_at") or "", reverse=True)
        return rows[:limit]

    def touch_conversation(self, user_id: str, conversation_id: str, *, deal_id: str | None = None, deal_source: str | None = None) -> None:
        row = self.get_conversation(user_id, conversation_id)
        if not row:
            return
        row["updated_at"] = _now()
        if deal_id and not row.get("deal_id"):
            row["deal_id"] = deal_id
            row["deal_source"] = deal_source

    def add_message(self, user_id: str, conversation_id: str, role: str, content: str, flags: list | None = None) -> dict:
        if self.get_conversation(user_id, conversation_id) is None:
            raise StoreUnavailable("Conversation not found for this user")
        row = {
            "id": str(uuid.uuid4()),
            "conversation_id": conversation_id,
            "user_id": str(user_id),
            "role": role,
            "content": content,
            "flags": flags or [],
            "created_at": _now(),
        }
        self.messages.append(row)
        self.touch_conversation(user_id, conversation_id)
        return row

    def list_messages(self, user_id: str, conversation_id: str) -> list[dict]:
        if self.get_conversation(user_id, conversation_id) is None:
            return []
        rows = [
            row for row in self.messages
            if row["conversation_id"] == conversation_id and str(row["user_id"]) == str(user_id)
        ]
        rows.sort(key=lambda row: row.get("created_at") or "")
        return rows

    def seed_marketplace_deal(self, row: dict) -> None:
        self.marketplace_deals[str(row.get("id"))] = row

    def get_marketplace_deal(self, deal_id: str) -> dict | None:
        row = self.marketplace_deals.get(str(deal_id))
        if row and row.get("status", "live") == "live":
            return row
        return None

    def get_memory(self, user_id: str) -> dict:
        from memory.store import get_memory_store
        items = get_memory_store().get("user", str(user_id), kind="profile", user_id=str(user_id))
        facts: dict = {}
        for item in items:
            if item.get("key") == "facts" and isinstance(item.get("content"), dict):
                facts = {key: value for key, value in item["content"].items() if not str(key).startswith("_")}
        usage = self.usage.get(str(user_id))
        if usage:
            facts = dict(facts)
            facts["_usage"] = usage
        return facts

    def save_memory(self, user_id: str, facts: dict) -> dict:
        from methodology import METHODOLOGY_VERSION
        from memory.store import get_memory_store
        incoming = dict(facts or {})
        usage = incoming.get("_usage")
        if isinstance(usage, dict):
            self.usage[str(user_id)] = usage
        public = {key: value for key, value in incoming.items() if not str(key).startswith("_")}
        get_memory_store().upsert([{
            "scope": "user",
            "subject_id": str(user_id),
            "user_id": str(user_id),
            "kind": "profile",
            "key": "facts",
            "content": public,
            "summary": "Profile facts",
            "source": "advisor",
            "methodology_version": METHODOLOGY_VERSION,
        }])
        saved = dict(public)
        if isinstance(usage, dict):
            saved["_usage"] = usage
        return saved

    def usage_today(self, user_id: str) -> int:
        facts = self.get_memory(user_id)
        usage = facts.get("_usage") or {}
        if usage.get("date") != _today():
            return 0
        try:
            return int(usage.get("count") or 0)
        except (TypeError, ValueError):
            return 0

    def increment_usage(self, user_id: str) -> int:
        facts = self.get_memory(user_id)
        usage = facts.get("_usage") or {}
        count = int(usage.get("count") or 0) if usage.get("date") == _today() else 0
        count += 1
        facts["_usage"] = {"date": _today(), "count": count}
        self.save_memory(user_id, facts)
        return count


class SupabaseAdvisorStore:
    """PostgREST access. Every read and write includes user_id."""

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

    def _request(self, method: str, table: str, *, params: dict | None = None, json_body: Any = None, prefer: str | None = None) -> Any:
        try:
            response = requests.request(
                method,
                f"{self.url}/rest/v1/{table}",
                params=params,
                json=json_body,
                headers=self._headers(prefer),
                timeout=12,
            )
        except requests.RequestException as exc:
            raise StoreUnavailable(
                "Advisor storage is unavailable. Apply supabase/migrations/20261207_advisor_conversations.sql and retry."
            ) from exc
        if response.status_code >= 400:
            logger.warning(
                "advisor store %s %s failed: %s %s",
                method,
                table,
                response.status_code,
                (response.text or "")[:300],
            )
            raise StoreUnavailable(
                "Advisor storage query failed. Apply supabase/migrations/20261207_advisor_conversations.sql "
                f"if the advisor tables are missing. ({response.status_code})"
            )
        if not response.content:
            return []
        try:
            return response.json()
        except ValueError as exc:
            raise StoreUnavailable("Advisor storage returned a non-JSON response.") from exc

    def get_saved_analysis(self, user_id: str, deal_id: str) -> dict | None:
        rows = self._request("GET", "saved_analyses", params=saved_analysis_filters(user_id, deal_id))
        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        if str(row.get("user_id") or "") != str(user_id):
            return None
        return row

    def get_screener_deal(self, user_id: str, deal_id: str) -> dict | None:
        rows = self._request("GET", "deals", params=screener_deal_filters(user_id, deal_id))
        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        if str(row.get("user_id") or "") != str(user_id):
            return None
        return row

    def create_conversation(self, user_id: str, deal_id: str | None, deal_source: str | None, title: str) -> dict:
        body = {
            "user_id": str(user_id),
            "deal_id": deal_id,
            "deal_source": deal_source,
            "title": title[:120],
        }
        rows = self._request(
            "POST",
            "advisor_conversations",
            json_body=body,
            prefer="return=representation",
        )
        if not isinstance(rows, list) or not rows:
            raise StoreUnavailable("Could not create the conversation.")
        return rows[0]

    def get_conversation(self, user_id: str, conversation_id: str) -> dict | None:
        rows = self._request(
            "GET",
            "advisor_conversations",
            params={
                "id": f"eq.{conversation_id}",
                "user_id": f"eq.{user_id}",
                "select": "id,user_id,deal_id,deal_source,title,created_at,updated_at",
                "limit": "1",
            },
        )
        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        if str(row.get("user_id") or "") != str(user_id):
            return None
        return row

    def list_conversations(self, user_id: str, limit: int = 50) -> list[dict]:
        rows = self._request(
            "GET",
            "advisor_conversations",
            params={
                "user_id": f"eq.{user_id}",
                "select": "id,deal_id,deal_source,title,created_at,updated_at",
                "order": "updated_at.desc",
                "limit": str(limit),
            },
        )
        return rows if isinstance(rows, list) else []

    def touch_conversation(self, user_id: str, conversation_id: str, *, deal_id: str | None = None, deal_source: str | None = None) -> None:
        body: dict[str, Any] = {"updated_at": _now()}
        if deal_id:
            body["deal_id"] = deal_id
            body["deal_source"] = deal_source
        self._request(
            "PATCH",
            "advisor_conversations",
            params={"id": f"eq.{conversation_id}", "user_id": f"eq.{user_id}"},
            json_body=body,
            prefer="return=minimal",
        )

    def add_message(self, user_id: str, conversation_id: str, role: str, content: str, flags: list | None = None) -> dict:
        if self.get_conversation(user_id, conversation_id) is None:
            raise StoreUnavailable("Conversation not found for this user")
        rows = self._request(
            "POST",
            "advisor_messages",
            json_body={
                "conversation_id": conversation_id,
                "user_id": str(user_id),
                "role": role,
                "content": content,
                "flags": flags or [],
            },
            prefer="return=representation",
        )
        self.touch_conversation(user_id, conversation_id)
        if not isinstance(rows, list) or not rows:
            raise StoreUnavailable("Could not save the message.")
        return rows[0]

    def list_messages(self, user_id: str, conversation_id: str) -> list[dict]:
        rows = self._request(
            "GET",
            "advisor_messages",
            params={
                "conversation_id": f"eq.{conversation_id}",
                "user_id": f"eq.{user_id}",
                "select": "id,role,content,flags,created_at",
                "order": "created_at.asc",
            },
        )
        return rows if isinstance(rows, list) else []

    def get_marketplace_deal(self, deal_id: str) -> dict | None:
        rows = self._request(
            "GET",
            "marketplace_deals",
            params={"id": f"eq.{deal_id}", "status": "eq.live", "select": "*", "limit": "1"},
        )
        if not isinstance(rows, list) or not rows:
            return None
        return rows[0]

    def get_memory(self, user_id: str) -> dict:
        from memory.store import get_memory_store
        try:
            items = get_memory_store().get("user", str(user_id), kind="profile", user_id=str(user_id))
        except Exception:
            items = []
        facts: dict = {}
        for item in items:
            if item.get("key") == "facts" and isinstance(item.get("content"), dict):
                facts = {key: value for key, value in item["content"].items() if not str(key).startswith("_")}
        if not facts:
            rows = self._request(
                "GET",
                "advisor_user_memory",
                params={"user_id": f"eq.{user_id}", "select": "facts", "limit": "1"},
            )
            if isinstance(rows, list) and rows and isinstance(rows[0].get("facts"), dict):
                facts = {key: value for key, value in rows[0]["facts"].items() if not str(key).startswith("_")}
                usage = rows[0]["facts"].get("_usage")
                if isinstance(usage, dict):
                    facts["_usage"] = usage
                return facts
        rows = self._request(
            "GET",
            "advisor_user_memory",
            params={"user_id": f"eq.{user_id}", "select": "facts", "limit": "1"},
        )
        if isinstance(rows, list) and rows and isinstance(rows[0].get("facts"), dict):
            usage = rows[0]["facts"].get("_usage")
            if isinstance(usage, dict):
                facts = dict(facts)
                facts["_usage"] = usage
        return facts

    def save_memory(self, user_id: str, facts: dict) -> dict:
        from methodology import METHODOLOGY_VERSION
        from memory.store import get_memory_store
        incoming = dict(facts or {})
        usage = incoming.get("_usage") if isinstance(incoming.get("_usage"), dict) else {"date": _today(), "count": 0}
        public = {key: value for key, value in incoming.items() if not str(key).startswith("_")}
        get_memory_store().upsert([{
            "scope": "user",
            "subject_id": str(user_id),
            "user_id": str(user_id),
            "kind": "profile",
            "key": "facts",
            "content": public,
            "summary": "Profile facts",
            "source": "advisor",
            "methodology_version": METHODOLOGY_VERSION,
        }])
        self._request(
            "POST",
            "advisor_user_memory",
            params={"on_conflict": "user_id"},
            json_body={"user_id": str(user_id), "facts": {"_usage": usage}, "updated_at": _now()},
            prefer="resolution=merge-duplicates,return=minimal",
        )
        saved = dict(public)
        saved["_usage"] = usage
        return saved

    def usage_today(self, user_id: str) -> int:
        usage = (self.get_memory(user_id).get("_usage") or {})
        if usage.get("date") != _today():
            return 0
        try:
            return int(usage.get("count") or 0)
        except (TypeError, ValueError):
            return 0

    def increment_usage(self, user_id: str) -> int:
        facts = self.get_memory(user_id)
        usage = facts.get("_usage") or {}
        count = int(usage.get("count") or 0) if usage.get("date") == _today() else 0
        count += 1
        facts["_usage"] = {"date": _today(), "count": count}
        self.save_memory(user_id, facts)
        return count


def memory_store() -> MemoryAdvisorStore:
    global _memory
    with _lock:
        if _memory is None:
            _memory = MemoryAdvisorStore()
        return _memory


def reset_memory_store() -> MemoryAdvisorStore:
    global _memory
    from memory.store import reset_memory_store as reset_items
    reset_items()
    with _lock:
        _memory = MemoryAdvisorStore()
        return _memory


def get_store():
    if _testing():
        return memory_store()
    url, key = _supabase_config()
    if url and key:
        return SupabaseAdvisorStore(url, key)
    return memory_store()
