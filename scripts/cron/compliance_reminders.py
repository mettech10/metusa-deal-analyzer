"""Daily compliance reminder dispatch.

POST /v1/compliance/reminders/dispatch. The route accepts
COMPLIANCE_CRON_SECRET, then BENCHMARK_CRON_SECRET.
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
        path="/v1/compliance/reminders/dispatch",
        secret_names=("COMPLIANCE_CRON_SECRET", "BENCHMARK_CRON_SECRET"),
        timeout=120,
    )


if __name__ == "__main__":
    raise SystemExit(main())
