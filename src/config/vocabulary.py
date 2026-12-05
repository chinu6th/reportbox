"""The application's own business vocabulary, read from its knowledge files (no LLM).

Prompts, user messages and the studio never name domain terms in code. They take them from here:
the glossary (``glossary_file``) and the data policy (``policy_file``) of the active application.

A glossary term may declare ``kind``: measure, dimension, entity or time. Without it the kind is inferred:
  - a term mapped to a ``balance_columns`` column of the policy -> measure (a balance)
  - a term mapped to a ``snapshot_columns`` column              -> time
  - a term mapped to a table (schema.table)                     -> entity
Balances are the measures mapped to ``balance_columns``; every other measure is a flow (summable over time).

With an empty glossary (a new application) every list is empty and the prompt examples fall back to
neutral placeholders; the request text and the knowledge base evidence still carry the real terms.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

KINDS = ("measure", "dimension", "entity", "time")
# neutral stand-ins used in prompt examples when the glossary does not (yet) provide a term
FALLBACK = {"measure_a": "<measure A>", "measure_b": "<measure B>", "dimension_a": "<category X>",
            "dimension_b": "<category Y>", "entity": "<item>", "balance": "<a balance measure>",
            "flow": "<a flow measure>", "snapshot": "snapshot date"}


def _read(path: Path | None) -> dict:
    if not path or not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _matches(rules: list[str], target: str) -> bool:
    target = target.lower()
    short = ".".join(target.split(".")[-2:])
    return any(rule.lower() in (target, short) for rule in rules)


def _kind(term: dict, balances: list[str], snapshots: list[str]) -> str | None:
    declared = str(term.get("kind") or "").lower()
    if declared in KINDS:
        return declared
    target = str(term.get("maps_to") or "")
    if not target:
        return None
    if _matches(balances, target):
        return "measure"
    if _matches(snapshots, target):
        return "time"
    return "entity" if target.count(".") == 1 else None


@lru_cache(maxsize=16)
def _vocabulary(glossary: str | None, policy: str | None, stamp: tuple, app_name: str) -> dict[str, Any]:
    terms = (_read(Path(glossary)) if glossary else {}).get("terms") or []
    rules = _read(Path(policy)) if policy else {}
    balance_rules, snapshot_rules = rules.get("balance_columns") or [], rules.get("snapshot_columns") or []
    by_kind: dict[str, list[str]] = {kind: [] for kind in KINDS}
    balances: list[str] = []
    for term in terms:
        if term.get("ambiguous") or not term.get("term"):
            continue  # ambiguous terms must be clarified, never used as examples
        kind = _kind(term, balance_rules, snapshot_rules)
        if kind:
            by_kind[kind].append(term["term"])
        if kind == "measure" and term.get("maps_to") and _matches(balance_rules, term["maps_to"]):
            balances.append(term["term"])
    measures = by_kind["measure"]
    flows = [m for m in measures if m not in balances]
    first = lambda items, i, key: items[i] if len(items) > i else FALLBACK[key]  # noqa: E731
    measure_a = first(flows or measures, 0, "measure_a")
    others = [m for m in balances + flows if m != measure_a]  # a second, different measure; a balance first
    return {
        "app_name": app_name,
        "measures": measures, "dimensions": by_kind["dimension"], "entities": by_kind["entity"],
        "balances": balances, "flows": flows, "times": by_kind["time"],
        # single terms for examples in prompts and messages (a neutral placeholder when the glossary has none)
        "measure_a": measure_a,
        "measure_b": first(others, 0, "measure_b"),
        "dimension_a": first(by_kind["dimension"], 0, "dimension_a"),
        "dimension_b": first(by_kind["dimension"], 1, "dimension_b"),
        "entity": first(by_kind["entity"], 0, "entity"),
        "balance": first(balances, 0, "balance"),
        "flow": first(flows, 0, "flow"),
        "snapshot": first(by_kind["time"], 0, "snapshot"),
    }


def domain_vocabulary(config: Any = None) -> dict[str, Any]:
    """The active application's vocabulary (cached until its glossary or policy file changes)."""
    if config is None:
        from . import get_config

        config = get_config()
    app = config.app
    glossary = config.path(app.glossary_file) if app.glossary_file else None
    policy = config.path(app.policy_file) if app.policy_file else None
    stamp = tuple(p.stat().st_mtime_ns if p and p.is_file() else 0 for p in (glossary, policy))
    return _vocabulary(str(glossary) if glossary else None, str(policy) if policy else None, stamp,
                       app.display_name)
