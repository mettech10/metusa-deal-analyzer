"""
Resolve the UK nation for a postcode via postcodes.io ``result.country``.

Do not infer from the outward code: border postcodes (e.g. TD, CH, SY, LD)
straddle nations. If the lookup fails, the caller defaults to England and
returns a note so the FE can ask the user.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Callable, Optional

POSTCODES_IO_URL = "https://api.postcodes.io/postcodes/{}"
_COUNTRY_TO_NATION = {
    "England": "england",
    "Scotland": "scotland",
    "Wales": "wales",
    # SDLT covers Northern Ireland with England.
    "Northern Ireland": "england",
}
_POSTCODE_RE = re.compile(r"^[A-Z]{1,2}[0-9][A-Z0-9]?[0-9][A-Z]{2}$")


def _fetch_country(postcode: str) -> Optional[str]:
    import requests

    resp = requests.get(POSTCODES_IO_URL.format(postcode), timeout=5)
    if resp.status_code != 200:
        return None
    return ((resp.json() or {}).get("result") or {}).get("country")


def normalise_postcode(postcode: str) -> Optional[str]:
    pc = re.sub(r"\s+", "", (postcode or "").upper())
    return pc if _POSTCODE_RE.match(pc) else None


@lru_cache(maxsize=4096)
def _cached(pc: str) -> Optional[str]:
    try:
        return _COUNTRY_TO_NATION.get(_fetch_country(pc) or "")
    except Exception:
        return None


def resolve_nation(
    postcode: str,
    fetch_country: Callable[[str], Optional[str]] | None = None,
) -> Optional[str]:
    """'england' | 'scotland' | 'wales', or None if it cannot be resolved."""
    pc = normalise_postcode(postcode)
    if not pc:
        return None
    if fetch_country is not None:
        try:
            return _COUNTRY_TO_NATION.get(fetch_country(pc) or "")
        except Exception:
            return None
    return _cached(pc)
