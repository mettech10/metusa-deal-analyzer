"""One registry over the methodology knowledge pack.

``advisor/knowledge/knowledge.json`` is the manifest. Topic files are the
source of truth and are read from disk on each selection (small, and tests
can see edits). Scoring is tag overlap plus keyword / phrase hits. No vector
index.

The advisor, engine explanations and finder summaries all read topics from
here. Each selected topic carries ``methodologyVersion``.

``00-advisor-policy.md`` and ``01-law-currency.md`` are always included.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

from advisor.strategies import KNOWN_TAGS
from methodology import METHODOLOGY_VERSION

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "advisor" / "knowledge"
MANIFEST_NAME = "knowledge.json"
ALWAYS_FILES = ("00-advisor-policy.md", "01-law-currency.md")

# Phrase → (topic id, bonus). Longer phrases are checked as substrings.
_PHRASES: tuple[tuple[str, str, int], ...] = (
    ("stamp duty", "sdlt-tax", 6),
    ("sdlt", "sdlt-tax", 6),
    ("multiple dwellings", "sdlt-tax", 5),
    ("section 21", "law-currency", 4),
    ("assured shorthold", "law-currency", 5),
    ("article 4", "hmo-legal", 6),
    ("hmo licence", "hmo-legal", 6),
    ("hmo license", "hmo-legal", 6),
    ("mandatory licence", "hmo-legal", 5),
    ("mandatory license", "hmo-legal", 5),
    ("selective licen", "hmo-legal", 5),
    ("additional licen", "hmo-legal", 5),
    ("room size", "hmo-legal", 4),
    ("use class", "hmo-legal", 3),
    ("cash flow", "deal-maths", 4),
    ("cashflow", "deal-maths", 3),
    ("below market", "valuation-comps", 5),
    ("comparable", "valuation-comps", 5),
    ("end value", "valuation-comps", 4),
    ("gdv", "development", 5),
    ("hotel cluster", "area-demand", 4),
    ("demand", "area-demand", 3),
    ("occupancy", "serviced-accommodation", 3),
    ("airbnb", "serviced-accommodation", 6),
    ("serviced accommodation", "serviced-accommodation", 6),
    ("short let", "serviced-accommodation", 4),
    ("short-let", "serviced-accommodation", 4),
    ("rent to rent", "rent-to-rent", 6),
    ("rent-to-rent", "rent-to-rent", 6),
    ("sublet", "rent-to-rent", 4),
    ("lease option", "lease-option", 6),
    ("option to buy", "lease-option", 5),
    ("refurb", "refurb-costing", 4),
    ("75%", "brrr-flip", 5),
    ("refinance", "brrr-flip", 5),
    ("refinance", "lender-refinance", 4),
    ("mortgage", "lender-refinance", 3),
    ("interest cover", "lender-refinance", 5),
    ("epc", "law-currency", 3),
    ("deposit", "tenancy-operations", 3),
    ("section 8", "tenancy-operations", 4),
    ("solicitor", "professional-advice", 3),
    ("tax adviser", "professional-advice", 4),
    ("knotweed", "property-risk", 5),
    ("leasehold", "property-risk", 4),
    ("maximum price", "due-diligence", 5),
    ("walk-away", "due-diligence", 3),
    ("roi", "core-screening", 3),
    ("yield", "core-screening", 2),
)

_STOPWORDS = {
    "this", "that", "with", "have", "from", "your", "deal", "does", "need",
    "what", "when", "where", "which", "would", "could", "should", "about",
    "there", "their", "them", "they", "into", "onto", "will", "just", "some",
    "much", "many", "than", "then", "also", "only", "been", "being", "were",
    "was", "are", "how", "why", "the", "and", "for", "not", "can", "you",
}


class KnowledgeError(RuntimeError):
    """The knowledge pack is missing or the manifest does not match the files."""


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, value))


def max_extra_topics() -> int:
    return _int_env("ADVISOR_MAX_TOPICS", 6, 1, 18)


@lru_cache(maxsize=1)
def load_manifest() -> dict:
    path = KNOWLEDGE_DIR / MANIFEST_NAME
    if not path.is_file():
        raise KnowledgeError(f"Knowledge manifest not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise KnowledgeError(f"Knowledge manifest is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise KnowledgeError("Knowledge manifest must be an object with a topics list")
    return data


def read_topic_file(filename: str) -> str:
    """Read one knowledge file. Rejects path traversal."""
    if not filename or "/" in filename or "\\" in filename or filename.startswith("."):
        raise KnowledgeError(f"Refusing knowledge path: {filename!r}")
    path = KNOWLEDGE_DIR / filename
    if not path.is_file():
        raise KnowledgeError(f"Knowledge file missing: {filename}")
    return path.read_text(encoding="utf-8")


def _topic_by_file(manifest: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for topic in manifest.get("topics") or []:
        filename = topic.get("file")
        if isinstance(filename, str):
            found[filename] = topic
    return found


def _tokens(question: str) -> list[str]:
    words = re.findall(r"[a-z0-9%]+", (question or "").lower())
    return [word for word in words if len(word) >= 4 and word not in _STOPWORDS]


def _is_universal(tags: set[str], all_tags: set[str]) -> bool:
    return bool(all_tags) and tags >= all_tags


def score_topic(topic: dict, strategies: set[str], question: str, all_tags: set[str]) -> int:
    """Higher is more relevant. Universal methodology files score below a specific hit."""
    tags = {str(tag) for tag in (topic.get("tags") or [])}
    score = 0
    if strategies and _is_universal(tags, all_tags):
        score += 1
    elif strategies and tags & strategies:
        score += 5
    elif not strategies and _is_universal(tags, all_tags):
        score += 1

    # Core screening is the first pass whenever a strategy is in play.
    if topic.get("id") == "core-screening" and strategies:
        score += 2

    haystack = " ".join(
        str(topic.get(key) or "") for key in ("id", "title", "when_to_use")
    ).lower()
    token_hits = 0
    for token in _tokens(question):
        if token in haystack:
            token_hits += 1
    score += min(token_hits, 4)

    q = (question or "").lower()
    topic_id = topic.get("id")
    for phrase, target, bonus in _PHRASES:
        if topic_id == target and phrase in q:
            score += bonus
    return score


def select_topics(strategies: list[str] | None, question: str, *, max_extra: int | None = None) -> list[dict]:
    """Return topic dicts in prompt order, each with ``body`` loaded from disk.

    The first entries are always the policy and the law-currency file, in
    that order. Remaining entries are the highest-scoring manifest topics.
    """
    manifest = load_manifest()
    by_file = _topic_by_file(manifest)
    all_tags = {str(tag) for tag in (manifest.get("strategy_tags") or KNOWN_TAGS)}
    strategy_set = {tag for tag in (strategies or []) if tag}
    limit = max_extra_topics() if max_extra is None else max_extra

    selected: list[dict] = []
    seen_ids: set[str] = set()

    for filename in ALWAYS_FILES:
        topic = dict(by_file.get(filename) or {"id": filename, "file": filename, "title": filename})
        topic["file"] = filename
        topic["body"] = read_topic_file(filename)
        topic["score"] = 10_000
        selected.append(topic)
        if topic.get("id"):
            seen_ids.add(str(topic["id"]))

    ranked: list[tuple[int, str, dict]] = []
    for topic in manifest.get("topics") or []:
        topic_id = str(topic.get("id") or "")
        filename = topic.get("file")
        if topic_id in seen_ids or not isinstance(filename, str):
            continue
        score = score_topic(topic, strategy_set, question, all_tags)
        ranked.append((score, topic_id, topic))

    ranked.sort(key=lambda item: (-item[0], item[1]))
    positive = [item for item in ranked if item[0] > 0]

    chosen = positive[:limit]
    if not chosen:
        # No strategy and no keyword hit: still give the model the first-pass pack.
        baseline_ids = ("core-screening", "deal-maths", "property-risk")
        by_id = {str(topic.get("id")): topic for _, _, topic in ranked}
        chosen = [(0, topic_id, by_id[topic_id]) for topic_id in baseline_ids if topic_id in by_id]

    for score, topic_id, topic in chosen:
        filename = topic.get("file")
        if not isinstance(filename, str) or filename in ALWAYS_FILES:
            continue
        loaded = dict(topic)
        loaded["body"] = read_topic_file(filename)
        loaded["score"] = score
        selected.append(loaded)
        seen_ids.add(topic_id)

    for topic in selected:
        topic["methodologyVersion"] = METHODOLOGY_VERSION
    return selected


def methodology_version() -> str:
    return METHODOLOGY_VERSION


def all_topics() -> list[dict]:
    """Manifest topics with the methodology version, bodies not loaded."""
    topics = []
    for topic in load_manifest().get("topics") or []:
        stamped = dict(topic)
        stamped["methodologyVersion"] = METHODOLOGY_VERSION
        topics.append(stamped)
    return topics


def topic_for(topic_id: str) -> dict | None:
    for topic in all_topics():
        if topic.get("id") == topic_id:
            return topic
    return None
