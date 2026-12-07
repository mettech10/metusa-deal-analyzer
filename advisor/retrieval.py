"""Load the knowledge pack and pick topic files for a question.

The implementation lives in ``knowledge.registry`` so the advisor, the engine
and the finder share one registry. Names here are the same ones callers and
tests already import.
"""

from knowledge.registry import (  # noqa: F401
    ALWAYS_FILES,
    KNOWLEDGE_DIR,
    MANIFEST_NAME,
    KnowledgeError,
    load_manifest,
    max_extra_topics,
    read_topic_file,
    score_topic,
    select_topics,
)
