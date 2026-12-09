"""Comparable statistics: median, IQR, sample size, date window, outliers.

Pure functions, no I/O. Used by POST /v1/comps/stats.

Method (returned verbatim in ``method`` so callers can cite it):

* Values must be positive finite numbers; anything else is dropped and
  counted in ``invalid_dropped``.
* Percentiles use linear interpolation between closest ranks (Hyndman &
  Fan type 7, the default in numpy and Excel ``PERCENTILE.INC``).
* Outliers: Tukey fences, values outside [p25 − 1.5·IQR, p75 + 1.5·IQR]
  of the full sample are removed. Needs at least 4 values; smaller samples
  are kept as-is.
* Statistics are then computed on the kept values. ``valuation_range`` is
  {low: p25, mid: median, high: p75}.
* Optional recency weighting (``half_life_months``): each kept comp is
  weighted 0.5^(age_months / half_life); ``weighted_mean`` and
  ``weighted_median`` are added. Comps without a date get weight 1 at
  as_of. The unweighted statistics are always returned.
* Confidence: n < 3 → low, 3–5 → medium, 6+ → high (n after outlier
  removal).
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Iterable

METHOD = (
    "tukey_fences_1.5_iqr; percentiles=linear_interpolation (Hyndman-Fan type 7); "
    "outlier removal needs n>=4; confidence n<3 low, 3-5 medium, 6+ high"
)
VALUE_KEYS = ("value", "price", "rent", "monthly_rent", "monthlyRent")
MIN_N = 3


class CompsError(ValueError):
    pass


def percentile(sorted_values: list[float], q: float) -> float:
    """Type-7 percentile of an already-sorted, non-empty list (q in 0..1)."""
    if not sorted_values:
        raise CompsError("percentile of empty sample")
    if not 0 <= q <= 1:
        raise CompsError("q must be between 0 and 1")
    h = (len(sorted_values) - 1) * q
    lo = math.floor(h)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (h - lo) * (sorted_values[hi] - sorted_values[lo])


def _value_of(comp: Any) -> float | None:
    raw = comp
    if isinstance(comp, dict):
        raw = next((comp[k] for k in VALUE_KEYS if comp.get(k) is not None), None)
    if isinstance(raw, bool):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _date_of(comp: Any) -> date | None:
    if not isinstance(comp, dict):
        return None
    raw = comp.get("date") or comp.get("date_sold") or comp.get("dateSold") or comp.get("listed_date")
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _months_between(earlier: date, later: date) -> float:
    return max(0.0, (later - earlier).days / 30.4375)


def _weighted_median(pairs: list[tuple[float, float]]) -> float:
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return pairs[-1][0]


def _r(x: float | None, dp: int = 2) -> float | None:
    return None if x is None else round(x, dp)


def comp_stats(
    comps: Iterable[Any],
    *,
    half_life_months: float | None = None,
    as_of: date | str | None = None,
) -> dict:
    """Summary statistics for a list of comps (dicts with a value key, or numbers)."""
    if half_life_months is not None and (not isinstance(half_life_months, (int, float)) or half_life_months <= 0):
        raise CompsError("half_life_months must be a positive number")
    if isinstance(as_of, str):
        try:
            as_of = date.fromisoformat(as_of[:10])
        except ValueError as exc:
            raise CompsError("as_of must be an ISO date") from exc

    items = list(comps)
    valid = [(v, _date_of(c)) for c in items if (v := _value_of(c)) is not None]
    invalid = len(items) - len(valid)

    base = {
        "n_input": len(items),
        "invalid_dropped": invalid,
        "method": METHOD,
    }
    if not valid:
        return {
            **base, "n": 0, "outliers_removed": 0, "outliers": [],
            "median": None, "mean": None, "p25": None, "p75": None, "iqr": None,
            "min": None, "max": None, "from": None, "to": None,
            "valuation_range": None, "confidence": "low",
        }

    values = sorted(v for v, _ in valid)
    outliers: list[float] = []
    kept = valid
    if len(values) >= 4:
        q1, q3 = percentile(values, 0.25), percentile(values, 0.75)
        lo_fence, hi_fence = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        kept = [(v, d) for v, d in valid if lo_fence <= v <= hi_fence]
        outliers = sorted(v for v, _ in valid if not lo_fence <= v <= hi_fence)

    kv = sorted(v for v, _ in kept)
    n = len(kv)
    p25, med, p75 = percentile(kv, 0.25), percentile(kv, 0.5), percentile(kv, 0.75)
    dates = sorted(d for _, d in kept if d)
    out = {
        **base,
        "n": n,
        "outliers_removed": len(outliers),
        "outliers": outliers,
        "median": _r(med),
        "mean": _r(sum(kv) / n),
        "p25": _r(p25),
        "p75": _r(p75),
        "iqr": _r(p75 - p25),
        "min": kv[0],
        "max": kv[-1],
        "from": dates[0].isoformat() if dates else None,
        "to": dates[-1].isoformat() if dates else None,
        "valuation_range": {"low": _r(p25), "mid": _r(med), "high": _r(p75)},
        "confidence": "low" if n < MIN_N else "medium" if n < 6 else "high",
    }

    if half_life_months is not None:
        ref = as_of or (dates[-1] if dates else date.today())
        pairs = [(v, 0.5 ** (_months_between(d, ref) / half_life_months) if d else 1.0) for v, d in kept]
        total_w = sum(w for _, w in pairs)
        out["weighted_mean"] = _r(sum(v * w for v, w in pairs) / total_w)
        out["weighted_median"] = _r(_weighted_median(pairs))
        out["half_life_months"] = half_life_months
        out["as_of"] = ref.isoformat()
    return out
