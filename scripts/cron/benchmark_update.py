"""Monthly benchmark refresh. POST /api/benchmarks/update?source=all.

The route checks X-Cron-Secret against BENCHMARK_CRON_SECRET.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.cron.http_call import run_post  # noqa: E402


def main() -> int:
    return run_post(
        path="/api/benchmarks/update",
        query="?source=all",
        secret_names=("BENCHMARK_CRON_SECRET",),
        timeout=1800,
    )


if __name__ == "__main__":
    raise SystemExit(main())
