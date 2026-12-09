"""
The one score scale for the Flask service.

Mirror of lib/score-bands.ts in dealcheck-uk. Keep the numbers identical:
tests/test_score_bands.py runs the same boundary table as the front end's
__tests__/scoreBands.test.ts.

    Score   Label         Colour   Verdict
    85+     Exceptional   teal     PROCEED
    70-84   Good Deal     green    PROCEED
    55-69   Fair Deal     amber    REVIEW
    40-54   Marginal      orange   REVIEW
    25-39   Weak Deal     red      AVOID
    <25     Poor Deal     red      AVOID

Verdict: PROCEED >= 70, REVIEW 40-69, AVOID < 40.

Pure module: no Flask, no I/O.
"""
from __future__ import annotations

import math

# Highest band first. `min` is the inclusive lower bound.
SCORE_BANDS = (
    {"min": 85, "label": "Exceptional", "colour": "teal"},
    {"min": 70, "label": "Good Deal", "colour": "green"},
    {"min": 55, "label": "Fair Deal", "colour": "amber"},
    {"min": 40, "label": "Marginal", "colour": "orange"},
    {"min": 25, "label": "Weak Deal", "colour": "red"},
    {"min": float("-inf"), "label": "Poor Deal", "colour": "red"},
)

VERDICT_THRESHOLDS = {"PROCEED": 70, "REVIEW": 40}

SCORE_COLOUR_HEX = {
    "teal": "#06b6d4",
    "green": "#10b981",
    "amber": "#f59e0b",
    "orange": "#f97316",
    "red": "#ef4444",
}


def _normalise(total) -> float:
    try:
        t = float(total)
    except (TypeError, ValueError):
        return 0.0
    return t if math.isfinite(t) else 0.0


def band_from_total(total) -> dict:
    """Return {"label", "colour"} for a 0-100 score."""
    t = _normalise(total)
    for band in SCORE_BANDS:
        if t >= band["min"]:
            return {"label": band["label"], "colour": band["colour"]}
    last = SCORE_BANDS[-1]
    return {"label": last["label"], "colour": last["colour"]}


def verdict_from_score(total) -> str:
    """PROCEED >= 70, REVIEW 40-69, AVOID < 40."""
    t = _normalise(total)
    if t >= VERDICT_THRESHOLDS["PROCEED"]:
        return "PROCEED"
    if t >= VERDICT_THRESHOLDS["REVIEW"]:
        return "REVIEW"
    return "AVOID"


def score_colour_hex(total) -> str:
    return SCORE_COLOUR_HEX[band_from_total(total)["colour"]]
