"""Three confidence scores shown with the SQL for review, and logged with the request.

- Business intent: how sure we are that the request was understood. Starts at 1.0; each question
  still open (an ambiguity the clarification rounds did not settle) costs open_question_cost (0.25),
  and each assumption the SQL makes on its own costs assumption_cost (0.10).
- Metadata match: how well the tables and columns are backed by the knowledge base. evidence_weight
  (0.5) times the best evidence score (reranked: meaning, keywords, metadata), plus the rest times the
  share of the SQL's columns that the evidence mentions. Not available when no knowledge evidence was used.
- SQL validation: 0 if any hard check failed (parse, read-only, known objects, policy, period,
  mapping, EXPLAIN); otherwise the Tree-of-Thought score (semantic fit, evidence coverage,
  simplicity). SQL edited by a reviewer passed validation but is not scored.

Every score is 0..1 with a level (high / medium / low) from settings.confidence (all values above live there). Deterministic: no LLM.
"""
from __future__ import annotations

from typing import Any

from ..config.schemas import ConfidenceConfig
from ..contracts import SQLCandidate, SQLContext
from .tot import evidence_coverage

NAMES = {"intent": "Business intent", "metadata": "Metadata match", "sql": "SQL validation"}


def _clamp(value: float) -> float:
    return round(max(0.0, min(1.0, value)), 2)


def level(score: float | None, high: float, medium: float) -> str:
    if score is None:
        return "n/a"
    return "high" if score >= high else "medium" if score >= medium else "low"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def intent_confidence(state: dict, selected: SQLCandidate, settings: ConfidenceConfig) -> tuple[float, str]:
    conflicts = (state.get("context") or {}).get("conflicts") or []
    open_questions = [c for c in conflicts if "AMBIGUOUS" in c]
    assumptions = [a for a in selected.assumptions if a.strip()]
    answered = len(state.get("clarifications") or {})
    score = _clamp(1.0 - settings.open_question_cost * len(open_questions)
                   - settings.assumption_cost * len(assumptions))
    basis = [f"{_plural(len(open_questions), 'open question')}" if open_questions else "no open questions",
             f"{_plural(answered, 'question')} answered" if answered else "",
             _plural(len(assumptions), "assumption") + " made by the SQL" if assumptions else "no assumptions"]
    return score, "; ".join(b for b in basis if b)


def metadata_confidence(state: dict, selected: SQLCandidate, validation: dict,
                        settings: ConfidenceConfig) -> tuple[float | None, str]:
    evidence = state.get("evidence") or []
    if not evidence:
        return None, "no knowledge evidence was used"
    best = max(float(e.get("score") or 0.0) for e in evidence)
    if "evidence" in selected.soft_scores:
        coverage = float(selected.soft_scores["evidence"])
    else:  # edited or chosen SQL: measure it the same way
        coverage = evidence_coverage(validation.get("columns") or [], SQLContext.model_validate(state["context"]))
    weight = settings.evidence_weight
    score = _clamp(weight * min(best, 1.0) + (1 - weight) * coverage)
    return score, f"best evidence {best:.2f}; {coverage:.0%} of the SQL's columns found in the evidence"


def sql_confidence(selected: SQLCandidate) -> tuple[float | None, str]:
    failed = [name for name, passed in selected.hard_checks.items() if not passed]
    if failed:
        return 0.0, "failed checks: " + ", ".join(failed)
    if not selected.soft_scores:
        return None, "edited by the reviewer: passed validation, not scored"
    parts = ", ".join(f"{k} {v:.2f}" for k, v in selected.soft_scores.items())
    return _clamp(selected.total_score), f"all checks passed; {parts}"


def confidence_scores(state: dict, selected: SQLCandidate, settings: ConfidenceConfig | None = None) -> dict[str, Any]:
    """{"intent"|"metadata"|"sql": {"name", "score", "level", "basis"}} for the selected SQL."""
    settings = settings or ConfidenceConfig()
    high, medium = settings.high, settings.medium
    validation = (state.get("validations") or {}).get(selected.candidate_id, {})
    results = {"intent": intent_confidence(state, selected, settings),
               "metadata": metadata_confidence(state, selected, validation, settings),
               "sql": sql_confidence(selected)}
    return {key: {"name": NAMES[key], "score": score, "level": level(score, high, medium), "basis": basis}
            for key, (score, basis) in results.items()}
