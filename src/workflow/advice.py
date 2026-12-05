"""Why a request escalated, in business words, and what to change for the next attempt (no LLM).

The SQL search, the grounding step and the verifier record precise error codes (RB-SQL-009, ...). A
business user cannot act on "No SQL candidate passed validation", so ``diagnose`` turns those codes into:

  headline     one sentence: what happened
  problems     what went wrong, what to change, who acts (you / data owner / system: send again /
               try later), how many candidate queries hit it
  understood   how the request was read (measures, groupings, filters, period), to spot a misreading
  suggestion   a reworded request that avoids the problems found (a starting point, to edit)
  retry_helps  False when rewording cannot help (the AI service was down or slow)
  feedback     a technical note for the SQL generator on the next attempt

All wording is in ``config/advice.yaml``; this module only decides which problems apply and fills in names.
Column names are shown as the application's glossary terms, and examples use its own vocabulary
(src/config/vocabulary.py), so no domain word is written in code.
"""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CODE = re.compile(r"(RB-[A-Z]+-\d{3}):\s*")
SQL_ESCALATIONS = ("No SQL candidate", "Best SQL candidate", "No mapping")
INVALID_SQL = ("RB-SQL-001", "RB-SQL-002", "RB-SQL-003", "RB-SQL-004", "RB-SQL-005")
MAX_MEASURES = 3
DEFAULT_ADVICE = Path(__file__).resolve().parents[2] / "config" / "advice.yaml"


@lru_cache(maxsize=8)
def load_advice(path: str | None = None) -> dict:
    return yaml.safe_load(Path(path or DEFAULT_ADVICE).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- glossary names
@lru_cache(maxsize=8)
def glossary_names(path: str | None) -> dict[str, str]:
    """{'schema.table.column': term, 'table.column': term, 'column': term} for every glossary term."""
    if not path or not Path(path).is_file():
        return {}
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    names: dict[str, str] = {}
    for term in data.get("terms") or []:
        target = str(term.get("maps_to") or "").lower()
        if target and term.get("term"):
            parts = target.split(".")
            for i in range(len(parts)):
                names.setdefault(".".join(parts[i:]), term["term"])
    return names


def business_name(reference: str, names: dict[str, str]) -> str:
    parts = reference.strip().strip("'\"").lower().split(".")
    for i in range(len(parts)):
        if ".".join(parts[i:]) in names:
            return names[".".join(parts[i:])]
    return parts[-1].replace("_", " ")


def _join(items: list[str]) -> str:
    items = list(dict.fromkeys(i for i in items if i))
    if not items:
        return ""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# --------------------------------------------------------------------------- problems
class _Builder:
    """Fills the wording of config/advice.yaml in, with the application's own words."""

    def __init__(self, advice: dict, vocabulary: dict) -> None:
        self.advice = advice
        self.words = {"snapshot": vocabulary.get("snapshot") or "snapshot date",
                      "dimension": vocabulary.get("dimension_a") or "a category"}

    def text(self, kind: str) -> dict:
        return self.advice["problems"][kind]

    def make(self, kind: str, *, codes: list[str] = (), attempts: int = 0, examples: list[str] = (),
             fields: list[str] = (), **values: Any) -> dict:
        text, values = self.text(kind), {**self.words, **values}
        return {"kind": kind, "problem": " ".join(text["problem"].format(**values).split()),
                "fix": " ".join(text["fix"].format(**values).split()), "who": text["who"],
                "codes": sorted(set(codes)), "attempts": attempts, "examples": list(examples)[:3],
                "fields": list(dict.fromkeys(fields))}


def _errors(candidates: list[dict]) -> dict[str, list[str]]:
    """{code: [messages]} over every pruned candidate; one candidate can carry several errors."""
    found: dict[str, list[str]] = {}
    for candidate in candidates:
        parts = CODE.split(candidate.get("prune_reason") or "")
        for code, message in zip(parts[1::2], parts[2::2]):
            found.setdefault(code, []).append(message.strip(" ;"))
    return found


def _sql_problems(candidates: list[dict], requirement: dict, names: dict[str, str], build: _Builder) -> list[dict]:
    by_code = _errors(candidates)
    count = Counter(code for candidate in candidates  # candidates affected per code, not error lines
                    for code in set(CODE.findall(candidate.get("prune_reason") or "")))
    period = (requirement.get("time_scope") or {}).get("description") or ""

    def named(code: str, pattern: str) -> list[str]:
        return [business_name(m, names) for msg in by_code.get(code, []) for m in re.findall(pattern, msg)]

    def common(*codes: str) -> dict:
        present = [c for c in codes if c in by_code]
        return {"codes": present, "attempts": sum(count[c] for c in present),
                "examples": [m for c in present for m in by_code[c]]}

    problems = []
    if "RB-SQL-009" in by_code:
        terms = _join(named("RB-SQL-009", r"balance ([\w.]+)")) or "the balance"
        text = build.text("balance_over_time")
        when = (text["when_period"] if period else text["when_no_period"]).format(terms=terms, period=period,
                                                                                    **build.words)
        problems.append(build.make("balance_over_time", terms=terms, when=when, **common("RB-SQL-009")))
    if "RB-SQL-008" in by_code:
        blocked = named("RB-SQL-008", r"column ([\w.]+) is blocked")
        problems.append(build.make("blocked_field", names=_join(blocked) or "personal data", fields=blocked,
                                   **common("RB-SQL-008")))
    if "RB-SQL-011" in by_code:
        wanted = _join([m for msg in by_code["RB-SQL-011"] for m in re.findall(r"asks for (.+?) but", msg)])
        problems.append(build.make("period_ignored", wanted=wanted or period or "the requested period",
                                   **common("RB-SQL-011")))
    if "RB-SQL-010" in by_code:
        columns = [c for msg in by_code["RB-SQL-010"]
                   for listed in re.findall(r"does not use (.+?), chosen", msg) for c in re.split(r",\s*", listed)]
        dropped = _join([business_name(c, names) for c in columns])
        problems.append(build.make("measure_dropped", dropped=dropped or "a measure the request asks for",
                                   **common("RB-SQL-010")))
    if "RB-SQL-007" in by_code or "RB-SQL-006" in by_code:
        fields = [business_name(m, names) for msg in by_code.get("RB-SQL-007", [])
                  for pair in re.findall(r"[Cc]olumn '(\w+)'|Unknown column: (\w+)", msg) for m in pair if m]
        missing = _join(fields + named("RB-SQL-006", r"table ([\w.]+)"))
        problems.append(build.make("unknown_field", missing=f" in that form ({missing})" if missing else "",
                                   **common("RB-SQL-007", "RB-SQL-006")))
    if any(c in by_code for c in INVALID_SQL):
        problems.append(build.make("invalid_sql", **common(*INVALID_SQL)))
    database = [c for c in by_code if c.startswith("RB-DB-")]
    if database:
        problems.append(build.make("database", **common(*database)))
    if len(requirement.get("measures") or []) > MAX_MEASURES:
        problems.append(build.make("too_broad", count=len(requirement["measures"])))
    return problems


def _verification_problem(reason: str, build: _Builder) -> dict:
    checks = build.advice["checks"]
    listed = reason.split("attempt(s):", 1)[-1]
    failed = [name for name in dict.fromkeys(re.findall(r"(\w+)(?: \[chart \d+\])?: ", listed)) if name in checks]
    found = _join([checks[name] for name in failed]) or "the report did not match the data"
    kind = "verification_request" if set(failed) & set(build.advice["request_side_checks"]) else "verification"
    problem = build.make(kind, found=found, codes=["RB-VERIFY-001"], examples=[reason], fields=failed)
    return problem | {"kind": "verification"}


def _other_problems(reason: str, state: dict, build: _Builder) -> list[dict]:
    """Escalations that did not come from SQL validation, recognised by a stable part of their message."""
    for kind, text in build.advice["problems"].items():
        if any(marker in reason for marker in text.get("match", [])):
            if kind == "verification":
                return [_verification_problem(reason, build)]
            codes = [state["error_code"]] if state.get("error_code") else []
            return [build.make(kind, codes=codes, examples=[reason])]
    return []


# --------------------------------------------------------------------------- the reading and the suggestion
def understood(requirement: dict) -> dict[str, str]:
    filters = [f"{f.get('field')} {f.get('operator')} {f.get('value')}" for f in requirement.get("filters") or []]
    return {
        "Measures": ", ".join(requirement.get("measures") or []) or "-",
        "Grouped by": ", ".join(requirement.get("dimensions") or []) or "-",
        "Filters": ", ".join(filters) or "-",
        "Period": (requirement.get("time_scope") or {}).get("description") or "not given",
        "Limit": str(requirement.get("limit") or "-"),
    }


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 2}


def suggestion(requirement: dict, problems: list[dict], date_hint: str) -> str:
    """A reworded request built from how the request was read, adjusted for the problems found."""
    kinds = {p["kind"] for p in problems}
    blocked = set().union(set(), *[_words(f) for p in problems if p["kind"] == "blocked_field" for f in p["fields"]])
    measures = [m for m in requirement.get("measures") or [] if not _words(m) & blocked]
    dimensions = [d for d in requirement.get("dimensions") or [] if not _words(d) & blocked]
    if "too_broad" in kinds or "unknown_field" in kinds:
        measures = measures[:MAX_MEASURES]
    if not measures:
        return ""
    text = ", ".join(measures)
    if dimensions:
        text += " by " + " and ".join(dimensions)
    filters = [f"{f.get('field')} {f.get('operator')} {f.get('value')}" for f in requirement.get("filters") or []]
    if filters:
        text += " where " + " and ".join(filters)
    period = (requirement.get("time_scope") or {}).get("description") or ""
    if "balance_over_time" in kinds and not period:
        text += f" as of {date_hint}"
    elif period:
        text += f" for {period}"
    if requirement.get("limit"):
        text += f", top {requirement['limit']}"
    return text[0].upper() + text[1:] + "."


# --------------------------------------------------------------------------- entry point
def diagnose(state: dict, *, glossary_file: str | None = None, advice_file: str | None = None,
             vocabulary: dict | None = None) -> dict[str, Any]:
    advice = load_advice(advice_file)
    build = _Builder(advice, vocabulary or {})
    reason = state.get("escalation") or "The request needs human attention."
    requirement = state.get("requirement") or {}
    from_sql = reason.startswith(SQL_ESCALATIONS)
    candidates = (state.get("candidates") or []) if from_sql else []
    problems = _sql_problems(candidates, requirement, glossary_names(glossary_file), build) if from_sql else []
    problems += [p for p in _other_problems(reason, state, build) if p["kind"] not in {q["kind"] for q in problems}]
    if from_sql and not problems:
        problems.append(build.make("unclear", examples=[reason]))
    headline = (advice["headline_tried"].format(count=len(candidates)) if candidates else "") + \
        (problems[0]["problem"] if problems else reason)
    retry_helps = not any(p["who"] == "try later" for p in problems)
    errors = [f"{', '.join(p['codes'])}: {p['examples'][0]}" for p in problems if p["codes"] and p["examples"]]
    return {
        "headline": headline,
        "reason": reason,
        "problems": problems,
        "understood": understood(requirement) if requirement else {},
        "suggestion": suggestion(requirement, problems, advice["date_hint"].format(**build.words))
        if retry_helps else "",
        "retry_helps": retry_helps,
        "feedback": (advice["feedback_prefix"] + "; ".join(errors))[:1500] if from_sql and errors else "",
    }
