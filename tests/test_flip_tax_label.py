"""P1-05 companion: the AI prompt names the flip tax the front end used."""
from app import flip_tax_label


def test_corporation_tax():
    assert flip_tax_label('ct', 25, 12500) == "Corporation Tax @ 25% = £12,500"


def test_trading_basis_is_not_called_cgt():
    label = flip_tax_label('income', 42, 21000)
    assert label == "Income Tax + Class 4 NIC (trading basis) @ 42% combined = £21,000"
    assert "Capital Gains" not in label


def test_cgt_and_legacy_default():
    assert flip_tax_label('cgt', 24, 11280) == "Capital Gains Tax @ 24% = £11,280"
    assert flip_tax_label(None, None, None) == "Capital Gains Tax @ 0% = £0"
