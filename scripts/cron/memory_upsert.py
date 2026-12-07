"""POST /v1/internal/memory/upsert when MEMORY_UPSERT_JSON is set.

MarketplacePublish already writes analysis_snapshot and gate_result rows.
This entrypoint is for a caller-supplied items payload. With the secret set
and no payload, it logs and exits 0. A missing secret is a failure.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.cron.http_call import run_post  # noqa: E402


def main() -> int:
    if not (os.environ.get("INTERNAL_CRON_SECRET") or "").strip():
        print("[cron] missing secret: set INTERNAL_CRON_SECRET", file=sys.stderr)
        return 1
    raw = (os.environ.get("MEMORY_UPSERT_JSON") or "").strip()
    if not raw:
        print(
            "[cron] memory upsert skipped: MEMORY_UPSERT_JSON is empty. "
            "MarketplacePublish writes analysis_snapshot and gate_result rows."
        )
        return 0
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"[cron] MEMORY_UPSERT_JSON is not JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(body, dict) or not isinstance(body.get("items"), list) or not body["items"]:
        print("[cron] MEMORY_UPSERT_JSON must be an object with a non-empty items list", file=sys.stderr)
        return 1
    return run_post(
        path="/v1/internal/memory/upsert",
        secret_names=("INTERNAL_CRON_SECRET",),
        body=body,
        timeout=60,
    )


if __name__ == "__main__":
    raise SystemExit(main())
