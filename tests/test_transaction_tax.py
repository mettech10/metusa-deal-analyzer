"""P2-01: shared transaction-tax module (SDLT / LBTT + ADS / LTT)."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tax_rules import TransactionTaxError, calculate_transaction_tax, load_params
from tax_rules.nation import normalise_postcode, resolve_nation

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "tax_golden.json").read_text())
AS_OF = date.fromisoformat(GOLDEN["as_of"])


def tax(price, nation="england", **buyer):
    return calculate_transaction_tax(price, nation, buyer, as_of=AS_OF)["tax"]


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=[c["name"] for c in GOLDEN["cases"]])
def test_golden_vectors(case):
    r = calculate_transaction_tax(case["price"], case["nation"], case["buyer"], as_of=AS_OF)
    assert r["tax"] == pytest.approx(case["tax"])
    assert r["rules_version"] == GOLDEN["rules_version"]
    assert sum(row["amount"] for row in r["breakdown"]) == pytest.approx(r["tax"])


# ── Boundaries (±£1) ─────────────────────────────────────────────────

ENGLAND_ADDITIONAL = [(5, 125000), (7, 250000), (10, 925000), (15, 1500000)]


def _england_additional(price):
    lo, total = 0, 0.0
    for rate, top in ENGLAND_ADDITIONAL + [(17, None)]:
        hi = price if top is None else min(price, top)
        if hi > lo:
            total += (hi - lo) * rate / 100
        if top is None or price <= top:
            break
        lo = top
    return round(total, 2)


@pytest.mark.parametrize("edge", [40000, 125000, 250000, 500000, 925000, 1500000])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_england_additional_edges(edge, delta):
    price = edge + delta
    expected = 0 if price < 40000 else _england_additional(price)
    assert tax(price, additional_dwelling=True) == pytest.approx(expected)


def test_ftb_edges():
    assert tax(300000, first_time_buyer=True) == 0
    assert tax(300001, first_time_buyer=True) == pytest.approx(0.05)
    assert tax(500000, first_time_buyer=True) == 10000
    # relief lost: standard rates on the whole price
    assert tax(500001, first_time_buyer=True) == pytest.approx(2500 + 250001 * 0.05)


def test_company_17pc_threshold_is_exclusive():
    assert tax(500000, type="company", company_relief_from_17pc=False) == 40000  # higher rates
    assert tax(500001, type="company", company_relief_from_17pc=False) == pytest.approx(500001 * 0.17)


@pytest.mark.parametrize(
    "price,expected",
    [
        (145000, 0), (145001, 0.02), (250000, 2100), (250001, 2100.05),
        (325000, 5850), (325001, 5850.10), (750000, 48350), (750001, 48350.12),
    ],
)
def test_scotland_lbtt_edges(price, expected):
    assert tax(price, "scotland", additional_dwelling=False) == pytest.approx(expected)


def test_scotland_ads_threshold():
    assert tax(39999, "scotland", additional_dwelling=True) == 0
    assert tax(40000, "scotland", additional_dwelling=True) == pytest.approx(3200)


@pytest.mark.parametrize(
    "price,main,higher",
    [
        (180000, 0, 9000), (180001, 0, 9000.09),
        (225000, 0, 9000 + 45000 * 0.085), (225001, 0.06, 9000 + 45001 * 0.085),
        (250000, 1500, 14950), (250001, 1500.06, 14950.10),
        (400000, 10500, 29950), (400001, 10500.075, 29950.125),
    ],
)
def test_wales_edges(price, main, higher):
    assert tax(price, "wales", additional_dwelling=False) == pytest.approx(main, abs=0.01)
    assert tax(price, "wales", additional_dwelling=True) == pytest.approx(higher, abs=0.01)


# ── Behaviour ────────────────────────────────────────────────────────

def test_result_shape_and_sources():
    r = calculate_transaction_tax(215000, "scotland", {"additional_dwelling": True}, as_of=AS_OF)
    assert r["tax_name"] == "LBTT + ADS"
    assert r["effective_rate"] == pytest.approx(18600 / 215000 * 100, abs=0.01)
    assert any("additional-dwelling-supplement" in s for s in r["sources"])
    assert r["breakdown"][-1]["band"].startswith("ADS 8%")


def test_wales_marks_unverified_tables():
    r = calculate_transaction_tax(215000, "wales", {}, as_of=AS_OF)
    assert r["tax_name"] == "LTT"
    assert any("not re-fetched" in n for n in r["notes"])


def test_non_resident_ignored_outside_england():
    assert tax(215000, "wales", uk_resident=False) == tax(215000, "wales")
    r = calculate_transaction_tax(215000, "wales", {"uk_resident": False}, as_of=AS_OF)
    assert any("no non-resident surcharge" in n for n in r["notes"])


def test_ftb_with_additional_dwelling_is_ignored_with_note():
    r = calculate_transaction_tax(215000, "england", {"first_time_buyer": True, "additional_dwelling": True}, as_of=AS_OF)
    assert r["tax"] == 12550
    assert any("First-time buyer relief cannot apply" in n for n in r["notes"])


def test_every_table_has_source_and_effective_key():
    params = load_params(AS_OF)
    for nation in ("england", "scotland", "wales"):
        for name, table in params[nation].items():
            if isinstance(table, dict):
                assert table["source_url"].startswith("https://"), (nation, name)
                assert "effective_from" in table, (nation, name)
                assert "verified" in table, (nation, name)


def test_errors():
    with pytest.raises(TransactionTaxError):
        calculate_transaction_tax(100000, "france", {}, as_of=AS_OF)
    with pytest.raises(TransactionTaxError):
        calculate_transaction_tax(-1, "england", {}, as_of=AS_OF)
    with pytest.raises(TransactionTaxError):
        calculate_transaction_tax(100000, "scotland", {"property_use": "non_residential"}, as_of=AS_OF)
    with pytest.raises(TransactionTaxError):
        calculate_transaction_tax(100000, "england", {}, as_of=date(2020, 1, 1))


def test_review_note_after_review_date():
    r = calculate_transaction_tax(215000, "england", {}, as_of=date(2027, 6, 1))
    assert any("due for review" in n for n in r["notes"])


# ── Nation from postcode ────────────────────────────────────────────

def test_postcode_resolution_uses_country_not_outward_code():
    # TD15 (Berwick) is an English postcode with a Scottish-looking area code.
    assert resolve_nation("TD15 1AA", fetch_country=lambda pc: "England") == "england"
    assert resolve_nation("EH1 1AA", fetch_country=lambda pc: "Scotland") == "scotland"
    assert resolve_nation("CF10 1AA", fetch_country=lambda pc: "Wales") == "wales"
    assert resolve_nation("BT1 1AA", fetch_country=lambda pc: "Northern Ireland") == "england"
    assert resolve_nation("not a postcode", fetch_country=lambda pc: "England") is None

    def boom(pc):
        raise RuntimeError("down")

    assert resolve_nation("EH1 1AA", fetch_country=boom) is None
    assert normalise_postcode(" eh1 1aa ") == "EH11AA"


# ── Backwards compatibility and parity ──────────────────────────────

def test_calculate_stamp_duty_wrapper_matches_module():
    from app import calculate_stamp_duty

    for price in (0, 39999, 40000, 125000, 215000, 300000, 925001, 2000000):
        assert calculate_stamp_duty(price) == tax(price, additional_dwelling=True)
        assert calculate_stamp_duty(price, second_property=False) == tax(price, additional_dwelling=False)
        assert calculate_stamp_duty(price, second_property=False, first_time_buyer=True) == tax(price, first_time_buyer=True)


def test_ltd_co_sdlt_agrees_with_module():
    """ltd_co/sdlt.py keeps its own rate packs; it must not drift from the shared rules."""
    from ltd_co.rates import load_rate_pack
    from ltd_co.sdlt import compute_sdlt

    pack = load_rate_pack("uk-2026-27-illustrative-v1")
    for price in (150000, 215000, 300000, 600000, 1200000):
        personal = compute_sdlt(consideration=Decimal(price), packs=pack, purchaser="personal_additional")
        assert float(personal.total) == pytest.approx(tax(price, additional_dwelling=True), abs=1)
        for relief in (True, False):
            company = compute_sdlt(
                consideration=Decimal(price), packs=pack, purchaser="company", rental_business_relief=relief
            )
            assert float(company.total) == pytest.approx(
                tax(price, type="company", company_relief_from_17pc=relief), abs=1
            )


# ── Endpoint ────────────────────────────────────────────────────────

@pytest.fixture()
def client():
    from app import app

    app.config["TESTING"] = True
    return app.test_client()


def test_endpoint_with_nation(client):
    res = client.post("/v1/tax/transaction", json={
        "price": 215000, "nation": "scotland", "buyer": {"additional_dwelling": True}, "as_of": "2026-12-08",
    })
    assert res.status_code == 200
    body = res.get_json()
    assert body["tax"] == 18600 and body["tax_name"] == "LBTT + ADS"
    assert body["nation_source"] == "request"
    assert body["rules_version"] == GOLDEN["rules_version"]


def test_endpoint_unresolved_postcode_defaults_to_england(client, monkeypatch):
    import tax_rules.nation as nation_mod

    monkeypatch.setattr(nation_mod, "_cached", lambda pc: None)
    res = client.post("/v1/tax/transaction", json={"price": 215000, "postcode": "ZZ99 9ZZ", "as_of": "2026-12-08"})
    body = res.get_json()
    assert res.status_code == 200
    assert body["nation"] == "england" and body["nation_source"] == "default"
    assert "defaulted to England" in body["notes"][0]


def test_endpoint_validation(client):
    assert client.post("/v1/tax/transaction", json={}).status_code == 400
    assert client.post("/v1/tax/transaction", json={"price": 1, "nation": "mars"}).status_code == 400
    assert client.post("/v1/tax/transaction", json={"price": 1, "as_of": "nope"}).status_code == 400


# ── FE mirror guard ─────────────────────────────────────────────────

# SHA-256 of tax_rules/params/2026-27.json. dealcheck-uk pins the same hash
# for its byte-identical copy (lib/tax/params-2026-27.json), so a change to
# either copy fails a test until both files and both pins are updated.
PARAMS_SHA256 = "4fe10ade9c894967078a951a6f31b7e5d2e3060f46960b53e7935e3cf6f85a54"


def test_params_file_hash_is_pinned_for_fe_mirror():
    import hashlib

    path = Path(__file__).resolve().parent.parent / "tax_rules" / "params" / "2026-27.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == PARAMS_SHA256
