"""Feedback rows keep the columns the reflection agent reads."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("FLASK_ENV", "testing")

from common.rate_limit import reset_rate_limits  # noqa: E402
from feedback.api import feedback_rows, reset_feedback  # noqa: E402
from memory.store import get_memory_store, reset_memory_store  # noqa: E402

USER = {"id": "11111111-1111-1111-1111-111111111111", "email": "a@metalyzi.co.uk"}


@pytest.fixture
def client(monkeypatch):
    import app as app_module
    import common.auth as auth

    reset_feedback()
    reset_memory_store()
    reset_rate_limits()
    monkeypatch.setattr(auth, "fetch_supabase_user", lambda token: USER if token == "token" else None)
    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    return app_module.app.test_client()


def test_feedback_columns_match_the_reflection_agent(client):
    response = client.post(
        "/v1/feedback",
        json={
            "targetType": "analysis",
            "targetId": "deal-1",
            "rating": "negative",
            "comment": "The cash figure looked high.",
            "strategy": "hmo",
            "scoreTotal": 62,
        },
        headers={"Authorization": "Bearer token"},
    )
    assert response.status_code == 201
    row = feedback_rows()[0]
    for column in ("rating", "comment", "strategy", "created_at"):
        assert column in row
    assert row["rating"] == "negative"
    assert row["comment"] == "The cash figure looked high."
    assert row["strategy"] == "hmo"
    assert row["created_at"]
    memory = get_memory_store().get("deal", "deal-1", kind="feedback", user_id=USER["id"])
    assert memory[0]["content"]["rating"] == "negative"
    assert memory[0]["kind"] == "feedback"


def test_feedback_rate_limit(client):
    for _ in range(20):
        ok = client.post(
            "/v1/feedback",
            json={"targetType": "advisor_message", "rating": "positive"},
            headers={"Authorization": "Bearer token"},
        )
        assert ok.status_code == 201
    blocked = client.post(
        "/v1/feedback",
        json={"targetType": "advisor_message", "rating": "positive"},
        headers={"Authorization": "Bearer token"},
    )
    assert blocked.status_code == 429
    assert blocked.get_json()["error"]["code"] == "rate_limited"
