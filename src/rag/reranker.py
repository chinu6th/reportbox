"""Deterministic reranking of vector-search candidates.

score = w_vector * cosine similarity
      + w_lexical * share of query words found in the chunk
      + w_metadata * 1 if the chunk's column (or table) name words all appear in the query
Identifiers are split on '_' and '.', so 'sales_value' matches a query that says 'sales'.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_WORD = re.compile(r"[a-z0-9]+")
STOP_WORDS = {
    "the", "a", "an", "of", "for", "by", "and", "or", "in", "on", "to", "is", "are", "with", "per", "our",
    "show", "me", "what", "which", "whose", "than", "more", "less", "all", "each", "list", "give", "from",
    "dim", "fact", "public", "value", "id",
}


def words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in STOP_WORDS}


@dataclass
class Candidate:
    id: str
    text: str
    metadata: dict[str, Any]
    vector_score: float
    lexical_score: float = 0.0
    metadata_score: float = 0.0
    score: float = 0.0
    parts: dict[str, float] = field(default_factory=dict)


def rerank(query: str, candidates: list[Candidate], weights: Any) -> list[Candidate]:
    query_words = words(query)
    for candidate in candidates:
        text_words = words(candidate.text)
        candidate.lexical_score = len(query_words & text_words) / len(query_words) if query_words else 0.0
        column_words = words(str(candidate.metadata.get("column") or ""))
        table_words = words(str(candidate.metadata.get("table") or "").split(".")[-1])
        if column_words and column_words <= query_words:
            candidate.metadata_score = 1.0
        elif not column_words and table_words and table_words <= query_words:
            candidate.metadata_score = 0.5
        else:
            candidate.metadata_score = 0.0
        candidate.score = (
            weights.vector * candidate.vector_score
            + weights.lexical * candidate.lexical_score
            + weights.metadata * candidate.metadata_score
        )
    return sorted(candidates, key=lambda c: (-c.score, -c.vector_score, c.id))
