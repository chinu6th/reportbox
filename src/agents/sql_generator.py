"""Agent B - SQL generator. The LLM calls used by the Tree-of-Thought search.

Each function renders a versioned prompt, asks for a typed contract and returns
it. Search, validation, scoring and pruning live in ``src/workflow/tot.py``.
"""
from __future__ import annotations

import re
from typing import Any

from ..contracts import (
    JudgeScores,
    MappingProposals,
    Requirement,
    SQLCandidate,
    SQLDraft,
    SQLDrafts,
)
from ..llm import get_llm

_FENCE = re.compile(r"^```(?:sql)?\s*|\s*```$", re.IGNORECASE)


def clean_sql(sql: str) -> str:
    return _FENCE.sub("", sql.strip()).strip().rstrip(";").strip()


class SQLGeneratorAgent:
    def __init__(self, generator: Any = None, judge: Any = None) -> None:
        self.generator = generator or get_llm("sql_generator")
        self.judge = judge or get_llm("sql_judge")

    def propose_mappings(self, *, app_name: str, dialect: str, requirement: Requirement,
                         context_text: str, feedback: str, k: int) -> MappingProposals:
        return self.generator.structured_prompt(
            "sql_generator.mapping", MappingProposals, app_name=app_name, dialect=dialect,
            requirement=requirement, context=context_text, feedback=feedback or "(none)", k=k,
        )

    def draft(self, *, app_name: str, dialect: str, requirement: Requirement, mapping: dict,
              context_text: str, feedback: str, n: int) -> SQLDrafts:
        return self.generator.structured_prompt(
            "sql_generator.draft", SQLDrafts, app_name=app_name, dialect=dialect, requirement=requirement,
            mapping=mapping, context=context_text, feedback=feedback or "(none)", n=n,
        )

    def repair(self, *, dialect: str, requirement: Requirement, context_text: str,
               sql: str, errors: list[str]) -> SQLDraft:
        return self.generator.structured_prompt(
            "sql_generator.repair", SQLDraft, dialect=dialect, requirement=requirement,
            context=context_text, sql=sql, errors=errors,
        )

    def score(self, *, requirement: Requirement, context_text: str, candidates: list[SQLCandidate]) -> JudgeScores:
        return self.judge.structured_prompt(
            "sql_judge.score", JudgeScores, requirement=requirement, context=context_text,
            candidates=[{"candidate_id": c.candidate_id, "sql": c.sql, "rationale": c.rationale} for c in candidates],
        )
