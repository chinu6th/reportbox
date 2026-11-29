"""RAG + SQL context builder (planner §5.4 / contract SQLContext).

Packages, within a token budget, everything SQL generation may use:
the clarified requirement, retrieved evidence (with source ids and index version),
live catalog facts for the relevant tables, the foreign keys that join them, the
dialect and policy version, plus any conflicts (weak, ambiguous or missing evidence).
SQL generation must use this context and nothing else.
"""
from __future__ import annotations

import re

from ..contracts import Evidence, ForeignKey, Requirement, SQLContext
from ..db.adapters.base import Catalog
from ..observability import Event, log_event
from .chunker import get_tokenizer


def _relevant_tables(evidence: list[Evidence], catalog: Catalog) -> set[str]:
    names = {f"{t.schema_name}.{t.name}" for t in catalog.tables}
    found = {e.table for e in evidence if e.table in names}
    for item in evidence:
        lowered = item.text.lower()
        found |= {name for name in names if name.split(".")[-1].lower() in lowered}
    return found


GENERIC = {"total", "sum", "count", "value", "values", "amount", "number", "name", "names", "date", "dates", "type",
           "level", "the", "and", "per", "by", "avg", "average", "of", "for", "with", "all", "each", "top", "latest",
           "month", "year", "id", "ids"}


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) >= 3 and w not in GENERIC}


def _term_tables(requirement: Requirement, catalog: Catalog) -> set[str]:
    """Tables with a column whose name matches a word of the requested measures, dimensions or filters
    (e.g. "account currency" -> dim_account.currency), so retrieval misses do not hide them."""
    terms = [*requirement.measures, *requirement.dimensions, *(f.field for f in requirement.filters)]
    words = set().union(*(_words(t) for t in terms)) if terms else set()
    found = set()
    for table in catalog.tables:
        for column in table.columns:
            if words & _words(column.name.replace("_", " ")) or column.name.lower() in words:
                found.add(f"{table.schema_name}.{table.name}")
    return found


def _connect(selected: set[str], catalog: Catalog) -> set[str]:
    """Add tables needed to join the selected ones (e.g. the fact table between two dimensions)."""
    edges: dict[str, set[str]] = {}
    for fk in catalog.foreign_keys:
        a, b = f"{fk.schema_name}.{fk.table}", f"{fk.ref_schema}.{fk.ref_table}"
        edges.setdefault(a, set()).add(b)
        edges.setdefault(b, set()).add(a)
    result = set(selected)
    for table, neighbours in edges.items():
        if table not in result and len(neighbours & selected) >= 2:
            result.add(table)
    return result


def build_context(
    requirement: Requirement,
    evidence: list[Evidence],
    catalog: Catalog,
    *,
    dialect: str,
    policy_version: str,
    max_tokens: int,
    min_score: float,
    full_schema_max_tables: int = 0,
) -> SQLContext:
    conflicts: list[str] = []
    if not evidence:
        conflicts.append("no knowledge evidence was retrieved for this request")
    elif max(e.score for e in evidence) < min_score:
        conflicts.append(f"weak evidence: best score {max(e.score for e in evidence):.2f} is below {min_score:.2f}")
    for item in evidence:
        if item.doc_type != "glossary":
            continue
        definition = item.text.split("Definition:", 1)[-1].strip()
        # Undefined metrics always block; an ambiguous term only matters if the
        # requirement has not already said which measure it means.
        if "NOT DEFINED" in item.text or ("AMBIGUOUS" in item.text and not requirement.measures):
            conflicts.append(f"term needs clarification ({item.source_id}): {definition}")

    if len(catalog.tables) <= full_schema_max_tables:
        tables = {f"{t.schema_name}.{t.name}" for t in catalog.tables}  # small schema: show all of it
    else:
        tables = _relevant_tables(evidence, catalog) | _term_tables(requirement, catalog)
    if not tables:
        tables = {f"{t.schema_name}.{t.name}" for t in catalog.tables}
        conflicts.append("evidence names no tables; the whole catalog is included")
    tables = _connect(tables, catalog)
    schema_tables = [t for t in catalog.tables if f"{t.schema_name}.{t.name}" in tables]
    foreign_keys = [
        fk for fk in catalog.foreign_keys
        if f"{fk.schema_name}.{fk.table}" in tables and f"{fk.ref_schema}.{fk.ref_table}" in tables
    ]

    context = SQLContext(
        requirement=requirement, evidence=sorted(evidence, key=lambda e: -e.score), tables=schema_tables,
        foreign_keys=foreign_keys, dialect=dialect, policy_version=policy_version, conflicts=conflicts,
    )
    tokenizer = get_tokenizer()
    used = tokenizer.count(render_context(context))
    while used > max_tokens and context.evidence:
        context.evidence.pop()  # drop the weakest evidence first
        context.truncated = True
        used = tokenizer.count(render_context(context))
    context.token_budget_used = used
    log_event(
        Event.CONTEXT_BUILT, f"context with {len(context.evidence)} evidence, {len(schema_tables)} tables",
        outcome="warn" if conflicts or context.truncated else "ok", tokens=used, truncated=context.truncated,
        tables=sorted(tables), conflicts=conflicts,
        index_version=evidence[0].index_version if evidence else None,
    )
    return context


def _fk_line(fk: ForeignKey) -> str:
    return f"{fk.schema_name}.{fk.table}.{fk.column} -> {fk.ref_schema}.{fk.ref_table}.{fk.ref_column}"


def render_context(context: SQLContext) -> str:
    """Plain-text form of the context, for prompts and for the reviewer."""
    lines = [f"DIALECT: {context.dialect}", f"POLICY VERSION: {context.policy_version}", "", "EVIDENCE:"]
    for item in context.evidence:
        lines.append(f"[{item.source_id} | {item.doc_type} | score {item.score:.2f} | index {item.index_version}]")
        lines.append(item.text)
    lines += ["", "TABLES (live catalog):"]
    for table in context.tables:
        cols = ", ".join(
            f"{c.name} {c.data_type}{' PK' if c.name in table.primary_key else ''}" for c in table.columns
        )
        lines.append(f"{table.schema_name}.{table.name}({cols})")
    if context.foreign_keys:
        lines += ["", "JOINS (foreign keys):"] + [_fk_line(fk) for fk in context.foreign_keys]
    if context.conflicts:
        lines += ["", "CONFLICTS / OPEN QUESTIONS:"] + [f"- {c}" for c in context.conflicts]
    return "\n".join(lines)
