"""marketplace_deals persistence. In-memory when tests or Supabase is absent."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone

import requests

_lock = threading.Lock()
_store: "MemoryMarketplaceStore | None" = None

# image_url and image_source stay. Galleries, thumbnails and portal blobs do not.
_KEEP_FIELDS = {"image_url", "image_source", "image_kind"}
_PHOTO_MARKERS = ("photo", "image_url", "images", "thumbnail", "picture", "portal")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _testing() -> bool:
    if os.environ.get("MARKETPLACE_FORCE_MEMORY") == "1":
        return True
    return os.environ.get("FLASK_ENV", "").lower() in {"testing", "test"}


def _config() -> tuple[str, str]:
    url = (os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
    return url, key


def strip_photo_fields(row: dict) -> dict:
    clean = {}
    for key, value in row.items():
        lowered = key.lower()
        if lowered in _KEEP_FIELDS:
            clean[key] = value
            continue
        if any(marker in lowered for marker in _PHOTO_MARKERS):
            continue
        if lowered == "image":
            image = value if isinstance(value, dict) else {}
            url = image.get("url") if isinstance(image.get("url"), str) else row.get("image_url")
            source = image.get("source") or image.get("kind") or row.get("image_source") or row.get("image_kind") or "placeholder"
            clean["image"] = {
                "source": source,
                "kind": source,
                "url": url,
                "lat": image.get("lat", row.get("lat")),
                "lng": image.get("lng", row.get("lng")),
            }
            continue
        clean[key] = value
    return clean


class MemoryMarketplaceStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def upsert(self, row: dict) -> dict:
        row = strip_photo_fields(row)
        source_type = row["source_type"]
        source_ref = row.get("source_ref")
        existing = None
        if source_ref:
            for current in self.rows.values():
                if current.get("source_type") == source_type and current.get("source_ref") == source_ref:
                    existing = current
                    break
        now = _now()
        saved = {
            **row,
            "id": existing["id"] if existing else row.get("id") or str(uuid.uuid4()),
            "first_seen": existing["first_seen"] if existing else row.get("first_seen") or now,
            "updated_at": now,
        }
        self.rows[saved["id"]] = saved
        return dict(saved)

    def get(self, deal_id: str) -> dict | None:
        row = self.rows.get(deal_id)
        return dict(row) if row else None

    def get_live(self, deal_id: str) -> dict | None:
        row = self.get(deal_id)
        if row and row.get("status") == "live":
            return row
        return None

    def list_live(self) -> list[dict]:
        return [dict(row) for row in self.rows.values() if row.get("status") == "live"]

    def all_rows(self) -> list[dict]:
        return [dict(row) for row in self.rows.values()]

    def mark(self, deal_id: str, **fields) -> None:
        if deal_id in self.rows:
            self.rows[deal_id].update(fields)
            self.rows[deal_id]["updated_at"] = _now()


class SupabaseMarketplaceStore:
    def __init__(self, url: str, key: str) -> None:
        self.url = url
        self.key = key

    def _headers(self, prefer: str | None = None) -> dict:
        headers = {"apikey": self.key, "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        if prefer:
            headers["Prefer"] = prefer
        return headers

    def _request(self, method, params=None, body=None, prefer=None):
        response = requests.request(
            method, f"{self.url}/rest/v1/marketplace_deals", params=params, json=body,
            headers=self._headers(prefer), timeout=15,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"marketplace store failed ({response.status_code})")
        if not response.content:
            return []
        return response.json()

    def upsert(self, row: dict) -> dict:
        row = strip_photo_fields(row)
        existing = None
        if row.get("source_ref"):
            found = self._request("GET", params={
                "source_type": f"eq.{row['source_type']}",
                "source_ref": f"eq.{row['source_ref']}",
                "select": "id",
                "limit": "1",
            })
            if isinstance(found, list) and found:
                existing = found[0]
        if existing:
            rows = self._request("PATCH", params={"id": f"eq.{existing['id']}"}, body=row, prefer="return=representation")
            return rows[0] if isinstance(rows, list) and rows else {**row, "id": existing["id"]}
        rows = self._request("POST", body=row, prefer="return=representation")
        return rows[0] if isinstance(rows, list) and rows else row

    def get(self, deal_id: str) -> dict | None:
        rows = self._request("GET", params={"id": f"eq.{deal_id}", "select": "*", "limit": "1"})
        return rows[0] if isinstance(rows, list) and rows else None

    def get_live(self, deal_id: str) -> dict | None:
        row = self.get(deal_id)
        if row and row.get("status") == "live":
            return row
        return None

    def list_live(self) -> list[dict]:
        rows = self._request("GET", params={"status": "eq.live", "select": "*", "order": "score.desc", "limit": "200"})
        return rows if isinstance(rows, list) else []

    def all_rows(self) -> list[dict]:
        rows = self._request("GET", params={"select": "*", "limit": "500"})
        return rows if isinstance(rows, list) else []

    def mark(self, deal_id: str, **fields) -> None:
        self._request("PATCH", params={"id": f"eq.{deal_id}"}, body=fields, prefer="return=minimal")


def marketplace_store():
    global _store
    with _lock:
        if _store is None:
            _store = MemoryMarketplaceStore()
        return _store


def reset_marketplace_store():
    global _store
    with _lock:
        _store = MemoryMarketplaceStore()
        return _store


def get_marketplace_store():
    if _testing():
        return marketplace_store()
    url, key = _config()
    if url and key:
        return SupabaseMarketplaceStore(url, key)
    return marketplace_store()
