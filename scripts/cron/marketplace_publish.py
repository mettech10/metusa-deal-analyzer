"""MarketplacePublish at 06:00 UTC. POST /v1/internal/marketplace/publish."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.cron.http_call import run_post  # noqa: E402


def main() -> int:
    return run_post(
        path="/v1/internal/marketplace/publish",
        secret_names=("INTERNAL_CRON_SECRET",),
        timeout=300,
        skip_feature_disabled=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
