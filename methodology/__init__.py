"""Methodology parameters for engine version 2026.12-v1.

``params.v1.json`` is the source the ``/v1/engine/methodology`` route serves.
Where a knowledge-pack sentence disagrees with this file, this file wins.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

METHODOLOGY_VERSION = "2026.12-v1"
ENGINE_VERSION = "flask-engine-1"
_PATH = Path(__file__).resolve().parent / "params.v1.json"


@lru_cache(maxsize=1)
def load_params() -> dict:
    data = json.loads(_PATH.read_text(encoding="utf-8"))
    if data.get("methodologyVersion") != METHODOLOGY_VERSION:
        raise RuntimeError("params.v1.json methodologyVersion does not match the package constant")
    return data


def defaults() -> dict:
    return load_params()["defaults"]


def targets() -> dict:
    return load_params()["targets"]


def clear_params_cache() -> None:
    load_params.cache_clear()
