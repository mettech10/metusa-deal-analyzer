"""Deal Advisor: auth, ownership, retrieval and review flag order.

The model is mocked. No Supabase and no provider calls.
"""
import json
import os
import sys
from pathlib import Path

import pytest

os.environ["ADVISOR_FORCE_MEMORY"] = "1"
os.environ["ADVISOR_ENABLED"] = "true"
os.environ.setdefault("FLASK_ENV", "testing")
os.environ.pop("ANTHROPIC_API_KEY", None)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from advisor.context import load_user_deal, saved_analysis_filters  # noqa: E402
from advisor.flags import FLAG_ORDER, detect_flags, sort_flags  # noqa: E402
from advisor.prompts import build_system_prompt  # noqa: E402
from advisor.retrieval import load_manifest, select_topics  # noqa: E402
from advisor.store import get_store, reset_memory_store  # noqa: E402
from advisor.plans import daily_limit  # noqa: E402

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"
DEAL_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OTHER_DEAL = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

USERS = {
    "token-a": {"id": USER_A, "email": "a@metalyzi.co.uk"},
    "token-b": {"id": USER_B, "email": "b@metalyzi.co.uk"},
}

MEMORY_JSON = json.dumps({
    "goals": ["cash flow"],
    "strategies": ["hmo"],
    "areas": ["Manchester"],
    "budget": "£200,000",
    "notes": [],
})

_KILLERS = {"permission_legality", "stale_law", "refinance_75", "cashflow"}
REVIEW_PAYLOAD = {
    "verdict": "go",
    "explanation": "Looks fine on a quick read.",
    "flags": [
        {
            "code": code,
            "severity": "deal_killer" if code in _KILLERS else "info" if code == "missing_data" else "warning",
            "title": code,
            "detail": f"detail for {code}",
        }
        for code in reversed(FLAG_ORDER)
    ],
    "missing_data": ["sold comparables"],
}


def _healthy(user_id: str, deal_id: str = DEAL_ID, cashflow: float = 400, roi: float = 22.4) -> dict:
    return {
        "id": deal_id,
        "user_id": user_id,
        "address": "42 Oakfield Avenue, Manchester",
        "postcode": "M14 6LT",
        "investment_type": "btl",
        "purchase_price": 150000,
        "monthly_cashflow": cashflow,
        "annual_cashflow": cashflow * 12,
        "gross_yield": 8.5,
        "deal_score": 78,
        "form_data": {
            "dealType": "BTL",
            "address": "42 Oakfield Avenue, Manchester",
            "postcode": "M14 6LT",
            "purchasePrice": 150000,
            "monthlyRent": 1100,
            "deposit": 25,
            "interestRate": 5,
            "tenure": "freehold",
            "_frontendMetrics": {
                "sdltAmount": 5123,
                "grossYield": 8.5,
                "monthlyCashFlow": cashflow,
                "annualCashFlow": cashflow * 12,
                "cashOnCashReturn": roi,
                "dealScore": 78,
            },
        },
        "results": {
            "stamp_duty": "5,123",
            "gross_yield": "8.50",
            "monthly_cashflow": cashflow,
            "net_annual_income": f"{cashflow * 12:,.0f}",
            "cash_on_cash": f"{roi:.2f}",
            "deal_score": 78,
            "deal_type": "BTL",
        },
    }


@pytest.fixture
def store():
    return reset_memory_store()


@pytest.fixture
def llm(monkeypatch):
    calls = []

    def fake_complete(**kwargs):
        calls.append(kwargs)
        purpose = kwargs.get("purpose")
        if purpose == "memory":
            content = MEMORY_JSON
        elif purpose == "review":
            content = json.dumps(REVIEW_PAYLOAD)
        else:
            content = "The engine figures are the ones to use for this deal."
        return {"content": content, "model": "mock", "tokens_used": 4, "cached": False}

    monkeypatch.setattr("advisor.llm.complete", fake_complete)
    return calls


@pytest.fixture
def client(monkeypatch, llm, store):
    import advisor.blueprint as blueprint
    import app as app_module

    monkeypatch.setattr(blueprint, "fetch_supabase_user", lambda token: USERS.get(token))
    app_module.app.config["TESTING"] = True
    app_module.limiter.enabled = False
    return app_module.app.test_client()


def _auth(token="token-a"):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


# ── Knowledge pack and retrieval ──────────────────────────────────────────

def test_manifest_files_exist_and_match():
    manifest = load_manifest()
    assert manifest["version"] == 1
    topics = manifest["topics"]
    assert len(topics) == 20
    for topic in topics:
        path = ROOT / "advisor" / "knowledge" / topic["file"]
        assert path.is_file(), topic["file"]
        raw = path.read_bytes()
        assert raw.strip()
        assert len(raw) == topic["size_bytes"]


def test_policy_file_order_matches_flag_codes():
    text = (ROOT / "advisor" / "knowledge" / "00-advisor-policy.md").read_text(encoding="utf-8")
    headings = []
    capture = False
    for line in text.splitlines():
        if line.startswith("## What to flag"):
            capture = True
            continue
        if capture and line.startswith("## "):
            break
        if capture and len(line) > 2 and line[0].isdigit() and line[1:3] == ". ":
            headings.append(line.split(". ", 1)[1])
    assert len(headings) == 8
    assert headings[0].startswith("Permission and legality")
    assert headings[1].startswith("Stale-law risk")
    assert headings[2].startswith("Fails the 75% refinance test")
    assert headings[3].startswith("Negative or near-zero monthly cash flow")
    assert headings[4].startswith("ROI below the target")
    assert headings[5].startswith("Valuation")
    assert headings[6].startswith("Weak demand evidence")
    assert headings[7].startswith("Missing data that blocks a verdict")
    assert len(FLAG_ORDER) == 8


def test_retrieval_always_includes_policy_and_law_and_scores_topics():
    hmo = select_topics(["hmo"], "Does this HMO need a mandatory licence and is there an Article 4 direction?")
    hmo_ids = [topic["id"] for topic in hmo]
    assert hmo_ids[0] == "advisor-policy"
    assert hmo_ids[1] == "law-currency"
    assert "hmo-legal" in hmo_ids

    sdlt = [topic["id"] for topic in select_topics(["btl"], "how is stamp duty calculated on this?")]
    assert sdlt[0] == "advisor-policy"
    assert "law-currency" in sdlt[:2]
    assert "sdlt-tax" in sdlt

    brrr = [topic["id"] for topic in select_topics(["brrrr"], "will the refinance work?")]
    assert "brrr-flip" in brrr

    sa = [topic["id"] for topic in select_topics(["sa"], "what occupancy do I need for airbnb")]
    assert "serviced-accommodation" in sa
    assert "hmo-legal" not in sa

    generic = [topic["id"] for topic in select_topics([], "hello")]
    assert generic[0] == "advisor-policy"
    assert generic[1] == "law-currency"
    assert "core-screening" in generic


def test_prompt_is_built_from_the_knowledge_files():
    topics = select_topics(["hmo"], "mandatory licence and article 4 room size")
    system = build_system_prompt(topics, mode="chat")
    assert "Do not bury a deal-killer under positives." in system
    assert "1 May 2026" in system
    assert "6.51" in system


def test_sort_flags_follows_policy_order():
    raw = [{"code": code, "severity": "warning", "title": code, "detail": ""} for code in reversed(FLAG_ORDER)]
    assert [flag["code"] for flag in sort_flags(raw)] == list(FLAG_ORDER)


def test_pro_daily_cap_is_higher_than_free():
    assert daily_limit("pro") > daily_limit("free")


def test_saved_analysis_query_filters_on_user_and_id():
    params = saved_analysis_filters(USER_A, DEAL_ID)
    assert params["user_id"] == f"eq.{USER_A}"
    assert params["id"] == f"eq.{DEAL_ID}"


def test_rejects_row_whose_user_id_does_not_match(store):
    poisoned = _healthy(USER_B, DEAL_ID)
    store.analyses[(USER_A, DEAL_ID)] = poisoned
    assert load_user_deal(USER_A, DEAL_ID) is None


def test_llm_wrapper_passes_advisor_model(monkeypatch):
    captured = {}

    def fake_gateway(**kwargs):
        captured.update(kwargs)
        return {"content": "ok", "model": kwargs.get("model"), "tokens_used": 1, "cached": False}

    monkeypatch.setenv("ADVISOR_MODEL", "claude-advisor-test")
    monkeypatch.setattr("advisor.llm.ai_gateway.complete", fake_gateway)
    from advisor.llm import complete

    complete(messages=[{"role": "user", "content": "hi"}], system="sys", max_tokens=50, purpose="chat")
    assert captured["model"] == "claude-advisor-test"
    assert captured["max_tokens"] == 50
    assert "purpose" not in captured


# ── HTTP ──────────────────────────────────────────────────────────────────

def test_feature_flag_off_hides_the_routes(client, monkeypatch, llm):
    monkeypatch.setenv("ADVISOR_ENABLED", "false")
    response = client.post("/v1/advisor/chat", json={"message": "hello"}, headers=_auth())
    assert response.status_code == 404
    assert response.get_json()["error"] == "advisor_disabled"
    assert llm == []


def test_chat_requires_bearer_token(client, llm):
    missing = client.post("/v1/advisor/chat", json={"message": "hello"})
    assert missing.status_code == 401
    assert missing.get_json()["error"] == "unauthorised"
    bad = client.post("/v1/advisor/chat", json={"message": "hello"}, headers=_auth("nope"))
    assert bad.status_code == 401
    assert llm == []


def test_chat_refuses_another_users_deal(client, store, llm):
    store.seed_analysis(_healthy(USER_A, DEAL_ID))
    response = client.post(
        "/v1/advisor/chat",
        json={"message": "Should I buy this?", "deal_id": DEAL_ID},
        headers=_auth("token-b"),
    )
    assert response.status_code == 404
    body = response.get_json()
    assert "own analyses" in body["message"]
    assert llm == []
    assert get_store().list_conversations(USER_B) == []


def test_chat_uses_engine_numbers_disclaimer_and_memory(client, store, llm):
    store.seed_analysis(_healthy(USER_A, DEAL_ID))
    first = client.post(
        "/v1/advisor/chat",
        json={"message": "What does the cash flow say?", "deal_id": DEAL_ID},
        headers=_auth(),
    )
    assert first.status_code == 200
    body = first.get_json()
    assert body["conversation_id"]
    assert body["deal_id"] == DEAL_ID
    assert "not financial, legal or tax advice" in body["reply"].lower()
    assert body["disclaimer"].startswith("This is general information")
    assert body["topics"][0] == "advisor-policy"
    assert "law-currency" in body["topics"]

    chat_calls = [call for call in llm if call.get("purpose") == "chat"]
    assert chat_calls
    assert "5123" in chat_calls[0]["messages"][-1]["content"]
    assert "Do not bury a deal-killer under positives." in chat_calls[0]["system"]
    memory_calls = [call for call in llm if call.get("purpose") == "memory"]
    assert memory_calls
    assert memory_calls[0]["max_tokens"] <= 400

    facts = get_store().get_memory(USER_A)
    assert "Manchester" in facts["areas"]
    assert facts["budget"] == "£200,000"

    second = client.post(
        "/v1/advisor/chat",
        json={"message": "And the yield?", "conversation_id": body["conversation_id"]},
        headers=_auth(),
    )
    assert second.status_code == 200
    second_chat = [call for call in llm if call.get("purpose") == "chat"][-1]
    assert "Manchester" in second_chat["messages"][-1]["content"]

    listed = client.get("/v1/advisor/conversations", headers=_auth()).get_json()
    assert len(listed["conversations"]) == 1
    detail = client.get(f"/v1/advisor/conversations/{body['conversation_id']}", headers=_auth())
    assert detail.status_code == 200
    roles = [message["role"] for message in detail.get_json()["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_conversation_is_not_visible_to_another_user(client, store):
    store.seed_analysis(_healthy(USER_A, DEAL_ID))
    created = client.post(
        "/v1/advisor/chat",
        json={"message": "Thoughts?", "deal_id": DEAL_ID},
        headers=_auth(),
    )
    conversation_id = created.get_json()["conversation_id"]
    assert client.get("/v1/advisor/conversations", headers=_auth("token-b")).get_json()["conversations"] == []
    hidden = client.get(f"/v1/advisor/conversations/{conversation_id}", headers=_auth("token-b"))
    assert hidden.status_code == 404


def test_negative_cashflow_is_flagged_before_lower_issues(client, store):
    store.seed_analysis(_healthy(USER_A, DEAL_ID, cashflow=-40, roi=4))
    response = client.post(
        "/v1/advisor/chat",
        json={"message": "Is this a buy?", "deal_id": DEAL_ID},
        headers=_auth(),
    )
    assert response.status_code == 200
    codes = [flag["code"] for flag in response.get_json()["flags"]]
    assert "cashflow" in codes
    assert codes.index("cashflow") < codes.index("roi")
    cashflow = next(flag for flag in response.get_json()["flags"] if flag["code"] == "cashflow")
    assert cashflow["severity"] == "deal_killer"
    assert "-40" in cashflow["detail"] or "£-40" in cashflow["detail"] or "-£40" in cashflow["detail"] or "£-40" in cashflow["detail"]


def test_section_21_is_a_stale_law_flag_without_a_deal(client):
    response = client.post(
        "/v1/advisor/chat",
        json={"message": "I will serve section 21 if the tenant does not leave."},
        headers=_auth(),
    )
    assert response.status_code == 200
    codes = [flag["code"] for flag in response.get_json()["flags"]]
    assert codes[0] == "stale_law"


def test_review_reorders_model_flags_and_clamps_verdict(client, store):
    store.seed_analysis(_healthy(USER_A, DEAL_ID))
    # The healthy record raises nothing on its own, so the model's order is what gets sorted.
    assert detect_flags(load_user_deal(USER_A, DEAL_ID), "")[0] == []
    response = client.post("/v1/advisor/review", json={"deal_id": DEAL_ID}, headers=_auth())
    assert response.status_code == 200
    body = response.get_json()
    assert [flag["code"] for flag in body["flags"]] == list(FLAG_ORDER)
    assert body["verdict"] == "stop"
    assert body["verdict_label"] == "Do not proceed on current facts"
    assert "sold comparables" in body["missing_data"]
    assert "not financial, legal or tax advice" in body["explanation"].lower()
    other = client.post("/v1/advisor/review", json={"deal_id": DEAL_ID}, headers=_auth("token-b"))
    assert other.status_code == 404


def test_free_tier_daily_cap_is_lower_than_pro(client, monkeypatch):
    monkeypatch.setenv("ADVISOR_DAILY_LIMIT_FREE", "1")
    monkeypatch.setenv("ADVISOR_DAILY_LIMIT_PRO", "5")
    monkeypatch.setenv("ADVISOR_FORCE_PLAN", "free")
    first = client.post("/v1/advisor/chat", json={"message": "First question about ROI."}, headers=_auth())
    assert first.status_code == 200
    blocked = client.post("/v1/advisor/chat", json={"message": "Second question about ROI."}, headers=_auth())
    assert blocked.status_code == 429
    assert blocked.get_json()["plan"] == "free"
    assert blocked.get_json()["limit"] == 1
    monkeypatch.setenv("ADVISOR_FORCE_PLAN", "pro")
    allowed = client.post("/v1/advisor/chat", json={"message": "Third question now I am on Pro."}, headers=_auth())
    assert allowed.status_code == 200


def test_stream_delivers_the_reply_and_disclaimer(client, store):
    store.seed_analysis(_healthy(USER_A, OTHER_DEAL))
    response = client.post(
        "/v1/advisor/chat",
        json={"message": "Summarise the engine output.", "deal_id": OTHER_DEAL, "stream": True},
        headers=_auth(),
    )
    assert response.status_code == 200
    assert response.mimetype == "text/event-stream"
    raw = response.get_data(as_text=True)
    assert "event: meta" in raw
    assert "event: delta" in raw
    assert "event: done" in raw
    assert "not financial, legal or tax advice" in raw.lower()
    assert OTHER_DEAL in raw
