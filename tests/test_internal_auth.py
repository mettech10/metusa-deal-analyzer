"""Internal cron auth fails closed."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("FLASK_ENV", "testing")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("INTERNAL_CRON_SECRET", raising=False)
    import app as app_module
    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    return app_module.app.test_client()


def test_unset_secret_is_503_and_wrong_secret_is_401(client, monkeypatch):
    monkeypatch.delenv("INTERNAL_CRON_SECRET", raising=False)
    missing = client.post("/v1/internal/memory/upsert", json={"items": []})
    assert missing.status_code == 503
    assert missing.get_json()["error"]["code"] == "internal_auth_unconfigured"
    monkeypatch.setenv("INTERNAL_CRON_SECRET", "correct-secret")
    wrong = client.post(
        "/v1/internal/memory/upsert",
        json={"items": []},
        headers={"X-Cron-Secret": "nope"},
    )
    assert wrong.status_code == 401
    assert wrong.get_json()["error"]["code"] == "unauthorised"
