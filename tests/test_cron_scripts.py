"""Cron entrypoints import, and they fail closed when their secret is unset."""

from __future__ import annotations

import importlib

import pytest

MODULES = (
    "scripts.cron.marketplace_publish",
    "scripts.cron.benchmark_update",
    "scripts.cron.compliance_reminders",
    "scripts.cron.memory_upsert",
)

_SECRETS = (
    "INTERNAL_CRON_SECRET",
    "BENCHMARK_CRON_SECRET",
    "COMPLIANCE_CRON_SECRET",
    "BACKEND_URL",
    "MEMORY_UPSERT_JSON",
)


@pytest.mark.parametrize("module_name", MODULES)
def test_cron_script_imports_and_fails_without_secret(module_name, monkeypatch, capsys):
    for name in _SECRETS:
        monkeypatch.delenv(name, raising=False)
    module = importlib.import_module(module_name)
    assert module.main() != 0
    captured = capsys.readouterr()
    assert "missing secret" in captured.err
