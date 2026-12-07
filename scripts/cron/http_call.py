"""POST a cron request at the Flask service. Never logs the secret."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def _secret(names: tuple[str, ...]) -> tuple[str, str]:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value, name
    return "", " or ".join(names)


def run_post(
    *,
    path: str,
    secret_names: tuple[str, ...],
    query: str = "",
    body: dict | None = None,
    timeout: int = 120,
    skip_feature_disabled: bool = False,
) -> int:
    """Return 0 on success. Return non-zero when the secret is missing or the call fails."""
    secret, label = _secret(secret_names)
    if not secret:
        print(f"[cron] missing secret: set {label}", file=sys.stderr)
        return 1
    base = (os.environ.get("BACKEND_URL") or "").strip().rstrip("/")
    if not base:
        print("[cron] missing BACKEND_URL", file=sys.stderr)
        return 1
    url = f"{base}{path}{query}"
    data = None if body is None else json.dumps(body).encode()
    headers = {"X-Cron-Secret": secret, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    print(f"[cron] POST {path}{query}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read(2000).decode("utf-8", "replace")
    except Exception as exc:
        print(f"[cron] request failed: {exc}", file=sys.stderr)
        return 1
    print(f"[cron] status {status} {raw[:500]}")
    if skip_feature_disabled and status == 404 and "feature_disabled" in raw:
        print("[cron] feature disabled; skipping")
        return 0
    if 200 <= status < 300:
        return 0
    print(f"[cron] failed with HTTP {status}", file=sys.stderr)
    return 1
