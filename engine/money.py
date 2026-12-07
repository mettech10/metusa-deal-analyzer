"""Half-away-from-zero rounding, matching the frontend Math.round."""

from __future__ import annotations

import math


def round_half_away(value: float, digits: int = 0) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    factor = 10 ** digits
    scaled = number * factor
    if scaled >= 0:
        rounded = math.floor(scaled + 0.5)
    else:
        rounded = math.ceil(scaled - 0.5)
    if digits == 0:
        return float(int(rounded))
    return rounded / factor


def r0(value: float) -> int:
    return int(round_half_away(value, 0))


def r2(value: float) -> float:
    return round_half_away(value, 2)
