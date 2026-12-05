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
# The shapes are SQL grammar, not plain English, so a BRD that says "grant access to the sales team",
# "users must not delete from the extract" or "update this set of reports" is not refused.
_PRIVILEGE = r"(select|insert|update|delete|all|usage|execute|create|references|truncate|trigger)"
_PROSE_OBJECT = r"(?!(the|a|an|this|that|these|those|it|them|our|your|their|my)\b)"
WRITE_PATTERN = re.compile(
    r"\b(insert\s+into|delete\s+from\s+" + _PROSE_OBJECT + r"[\w.\"]+|drop\s+(table|schema|database)|"
    r"truncate\s+|alter\s+table|update\s+[\w.\"]+\s+set\s+[\w.\"]+\s*=|"
    r"grant\s+" + _PRIVILEGE + r"\b[\w\s,]*?\bon\b|revoke\s+" + _PRIVILEGE + r"\b[\w\s,]*?\bon\b)",
    re.IGNORECASE,
)

# A presentation preference counts only when the requester named one; otherwise Agent C chooses.
OUTPUT_WORDS = {
    "table": r"\btables?\b|\btabular\b",
    "bar": r"\bbars?\b|\bcolumn charts?\b",
    "hbar": r"\bhorizontal bars?\b",
    "grouped_bar": r"\b(grouped|clustered|side[- ]by[- ]side) (bars?|columns?)\b",
    "stacked_bar": r"\bstacked (bars?|columns?)\b",
    "stacked_bar_100": r"\b100\s?%\s*stacked\b|\bpercent(age)? stacked\b",
    "bullet": r"\bbullet (charts?|graphs?)\b",
    "combo": r"\bcombo\b|\bcombination chart\b|\bbars? (and|with) (a )?lines?\b",
    "line": r"\bline\b",
    "area": r"\barea (charts?|graphs?)\b",
    "stacked_area": r"\bstacked area\b",
    "waterfall": r"\bwaterfall\b|\bbridge chart\b|\bprofit bridge\b",
    "gantt": r"\bgantt\b",
    "pie": r"\bpie\b",
    "donut": r"\b(donut|doughnut)\b",
    "treemap": r"\btree\s?maps?\b",
    "sunburst": r"\bsunburst\b",
    "histogram": r"\bhistograms?\b|\bfrequency distribution\b",
    "box": r"\bbox(\s*(and|&)\s*whiskers?|\s*plots?)\b",
    "scatter": r"\bscatter\b",
    "bubble": r"\bbubble (charts?|plots?)\b",
    "heatmap": r"\bheat\s?maps?\b",
    "funnel": r"\bfunnel\b",
    "sankey": r"\bsankey\b",
    "map": r"\bchoropleth\b|\b(dot|geo|geographic|world|regional) maps?\b|\bon a map\b",
    "kpi": r"\bkpi\b|\bsingle (number|figure)\b",
}
# a more specific name contains a general one ("stacked bar" also says "bar"): the specific one wins
GENERAL = {"hbar": ["bar"], "grouped_bar": ["bar"], "stacked_bar": ["bar"], "stacked_bar_100": ["stacked_bar", "bar"],
           "combo": ["bar", "line"], "stacked_area": ["area"], "bubble": ["scatter"]}


def requested_output(text: str, proposed: str | None, *, document: bool = False) -> str | None:
    named = [kind for kind, pattern in OUTPUT_WORDS.items() if re.search(pattern, text, re.IGNORECASE)]
    named = [kind for kind in named if not any(kind in GENERAL.get(other, []) for other in named)]
    if proposed in named:
        return proposed
    # In a document, chart words also appear in prose ("line of business", "the tables below"): only the
    # model's reading of the layout section counts, never a word found somewhere in the text.
    return None if document else (named[0] if len(named) == 1 else None)


# A requirement document is searched section by section: one query per part, so every metric and
# dimension it names finds its definition (a whole BRD as one query is diluted, or too long to embed).
DOCUMENT_PART_CHARS = 1500
DOCUMENT_MAX_PARTS = 8


def document_queries(text: str, part_chars: int = DOCUMENT_PART_CHARS, max_parts: int = DOCUMENT_MAX_PARTS) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n(?=#)", text) if p.strip()]
    parts: list[str] = []
    current = ""
    for paragraph in paragraphs:
        while len(paragraph) > part_chars:  # a very long paragraph is cut, not dropped
            head, paragraph = paragraph[:part_chars], paragraph[part_chars:]
            if current:
                parts.append(current)
                current = ""
            parts.append(head)
        if current and len(current) + len(paragraph) + 2 > part_chars:
            parts.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        parts.append(current)
    return parts[:max_parts]


def search_document(retriever: Any, text: str, *, top_k: int, exclude: tuple[str, ...] = ()) -> list[Evidence]:
    """Evidence for every part of a document: best score per chunk, highest first, at most ``top_k``."""
    best: dict[str, Evidence] = {}
    for query in document_queries(text):
        for evidence in retriever.search(query, top_k=top_k):
            if evidence.doc_type in exclude:
                continue
            known = best.get(evidence.source_id)
            if known is None or evidence.score > known.score:
                best[evidence.source_id] = evidence
    return sorted(best.values(), key=lambda e: e.score, reverse=True)[:top_k]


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
    is_document = source == "document"
    out: InterpretedRequest = llm.structured_prompt(
        "interpreter.parse", InterpretedRequest, app_name=app_name, request_text=request_text,
        clarifications=clarifications, evidence=format_evidence(evidence),
        source="document" if is_document else "prompt",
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
        output=requested_output(" ".join([request_text, *clarifications.values()]), out.output, document=is_document),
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
