"""Agent A - requirement interpreter (business language -> structured Requirement).

The LLM proposes the interpretation; deterministic code then enforces the
non-negotiables: an obvious data-modification request is always refused, and
the result is a validated ``Requirement`` contract.
"""
from __future__ import annotations

import re
from typing import Any

from ..contracts import Evidence, Filter, InterpretedRequest, Requirement, TimeScope
from ..llm import get_llm
from ..observability import Event, log_event

# Safety net on top of the model's judgement: SQL-like write phrasing is always a write request.
WRITE_PATTERN = re.compile(
    r"\b(insert\s+into|delete\s+from|drop\s+(table|schema|database)|truncate\s+|alter\s+table|"
    r"update\s+[\w.]+\s+set|grant\s+\w+|revoke\s+\w+)", re.IGNORECASE,
)

# A presentation preference counts only when the requester named one; otherwise Agent C chooses.
OUTPUT_WORDS = {"table": r"\btables?\b|\btabular\b", "bar": r"\bbars?\b|\bcolumn chart\b",
                "line": r"\bline\b", "pie": r"\bpie\b", "kpi": r"\bkpi\b|\bsingle (number|figure)\b"}


def requested_output(text: str, proposed: str | None) -> str | None:
    named = [kind for kind, pattern in OUTPUT_WORDS.items() if re.search(pattern, text, re.IGNORECASE)]
    return proposed if proposed in named else (named[0] if len(named) == 1 else None)


def format_evidence(evidence: list[Evidence]) -> str:
    return "\n\n".join(f"[{e.source_id}]\n{e.text}" for e in evidence) or "(no evidence retrieved)"


def interpret(
    request_text: str,
    *,
    clarifications: dict[str, str],
    evidence: list[Evidence],
    request_id: str,
    app_id: str,
    app_name: str,
    source: str = "prompt",
    llm: Any = None,
) -> tuple[Requirement, InterpretedRequest]:
    llm = llm or get_llm("interpreter")
    out: InterpretedRequest = llm.structured_prompt(
        "interpreter.parse", InterpretedRequest, app_name=app_name, request_text=request_text,
        clarifications=clarifications, evidence=format_evidence(evidence),
    )
    if WRITE_PATTERN.search(request_text) and not out.is_write_request:
        out = out.model_copy(update={
            "is_write_request": True,
            "refusal_reason": out.refusal_reason or "The request asks to modify data; this assistant only reads data.",
        })
    # Questions already answered must not come back.
    answered = {q.strip().lower() for q in clarifications}
    ambiguities = [q for q in out.ambiguities if q.strip().lower() not in answered]

    requirement = Requirement(
        request_id=request_id,
        app_id=app_id,
        title=out.title or request_text[:80],
        intent=out.intent,
        measures=out.measures,
        dimensions=out.dimensions,
        filters=[Filter(field=f.field, operator=f.operator, value=f.value) for f in out.filters],
        time_scope=TimeScope(description=out.time_scope) if out.time_scope else None,
        sort=out.sort,
        limit=out.limit if out.limit and out.limit > 0 else None,
        output=requested_output(" ".join([request_text, *clarifications.values()]), out.output),
        ambiguities=ambiguities,
        clarifications=clarifications,
        source="document" if source == "document" else "prompt",
        is_write_request=out.is_write_request,
        undefined_terms=out.undefined_terms,
        refusal_reason=out.refusal_reason,
    )
    if ambiguities:
        log_event(Event.INTERPRETER_CLARIFICATION_REQUESTED, f"{len(ambiguities)} question(s)",
                  questions=ambiguities)
    log_event(
        Event.INTERPRETER_COMPLETED, requirement.intent[:200],
        outcome="warn" if (ambiguities or out.undefined_terms or out.is_write_request) else "ok",
        measures=requirement.measures, dimensions=requirement.dimensions,
        undefined_terms=out.undefined_terms, is_write_request=out.is_write_request,
    )
    return requirement, out
