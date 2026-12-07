"""Public health probes do not require auth or a database."""

from __future__ import annotations

import os

os.environ.setdefault("FLASK_ENV", "testing")


def test_health_and_api_health_are_public():
    import app as app_module

    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    client = app_module.app.test_client()

    live = client.get("/health")
    assert live.status_code == 200
    assert live.get_json() == {"status": "ok"}

    legacy = client.get("/api/health")
    assert legacy.status_code == 200
    assert legacy.get_json() == {"status": "ok"}
