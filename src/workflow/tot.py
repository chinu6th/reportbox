"""Tree-of-Thought SQL search (planner §9) as a LangGraph subgraph.

    propose_mappings (depth 1) -> draft_sql (2) -> hard_check (3) -> [repair (5) -> hard_check]
    -> soft_score (4) -> select

- A thought is one schema mapping or one SQL candidate, with its evidence and checks.
- Hard gates prune: mapping targets outside the context; SQL failing the deterministic
  validator (parse, read-only, tables, columns, policy) or the database EXPLAIN.
- Soft score = semantic fit (LLM judge) * w1 + evidence coverage * w2 + simplicity * w3.
- Beam: keep the best ``beam_width``; the best must reach ``min_score`` or the search
  escalates to the user. A score can never override a failed hard gate.
All widths, depths, weights and thresholds come from settings.tot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, TypedDict

import sqlglot
from langgraph.graph import END, START, StateGraph
from sqlglot import exp

from ..contracts import Requirement, SchemaMapping, SQLCandidate, SQLContext
from ..observability import Event, ReportBoxError, log_event
from ..agents.sql_generator import SQLGeneratorAgent, clean_sql


class ToTState(TypedDict, total=False):
    candidates: list[dict]
    mappings: list[dict]
    validations: dict[str, dict]
    repaired: bool
    selected: dict | None
    alternatives: list[dict]
    escalation: str


@dataclass
class ToTResult:
    selected: SQLCandidate | None
    alternatives: list[SQLCandidate]
    candidates: list[SQLCandidate]
    mappings: list[SchemaMapping]
    validations: dict[str, dict]
    escalation: str = ""
    depth_reached: int = 0
    log: list[str] = field(default_factory=list)


def _normalise(sql: str, dialect: str) -> str:
    try:
        return sqlglot.parse_one(sql, read=dialect).sql(dialect=dialect, comments=False).lower()
    except Exception:
        return " ".join(sql.lower().split())


def simplicity(sql: str, dialect: str) -> float:
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return 0.0
    joins = len(list(tree.find_all(exp.Join)))
    subqueries = len(list(tree.find_all(exp.Subquery)))
    ctes = len(list(tree.find_all(exp.CTE)))
    return round(1.0 / (1.0 + 0.1 * joins + 0.25 * subqueries + 0.1 * ctes), 4)


def evidence_coverage(columns: list[str], context: SQLContext) -> float:
    """Share of referenced columns that the retrieved evidence talks about."""
    if not columns:
        return 1.0
    text = " ".join(e.text.lower() for e in context.evidence)
    covered = 0
    for qualified in columns:
        parts = qualified.lower().split(".")
        table_column = ".".join(parts[-2:])
        if table_column in text or parts[-1] in text:
            covered += 1
    return round(covered / len(columns), 4)


class TreeOfThought:
    def __init__(self, gateway: Any, config: Any, agent: SQLGeneratorAgent | None = None) -> None:
        self.gateway = gateway
        self.config = config
        self.tot = config.settings.tot
        self.agent = agent or SQLGeneratorAgent()
        self._job: dict[str, Any] = {}
        graph = StateGraph(ToTState)
        graph.add_node("propose_mappings", self._propose_mappings)
        graph.add_node("draft_sql", self._draft_sql)
        graph.add_node("hard_check", self._hard_check)
        graph.add_node("repair", self._repair)
        graph.add_node("soft_score", self._soft_score)
        graph.add_node("select", self._select)
        graph.add_edge(START, "propose_mappings")
        graph.add_conditional_edges("propose_mappings", lambda s: "draft_sql" if s.get("mappings") else "select")
        graph.add_edge("draft_sql", "hard_check")
        graph.add_conditional_edges("hard_check", self._after_check)
        graph.add_edge("repair", "hard_check")
        graph.add_edge("soft_score", "select")
        graph.add_edge("select", END)
        self.graph = graph.compile()

    # ----------------------------------------------------------------- public
    def run(self, requirement: Requirement, context: SQLContext, context_text: str, feedback: str = "") -> ToTResult:
        self._job = {"requirement": requirement, "context": context, "context_text": context_text,
                     "feedback": feedback, "dialect": self.gateway.dialect, "adapter": self.gateway.adapter_name,
                     "app_name": self.config.app.display_name}
        out = self.graph.invoke({"candidates": [], "mappings": [], "validations": {}, "repaired": False})
        candidates = [SQLCandidate.model_validate(c) for c in out.get("candidates", [])]
        selected = SQLCandidate.model_validate(out["selected"]) if out.get("selected") else None
        depth = 5 if out.get("repaired") else (4 if any(not c.pruned for c in candidates) else 3)
        return ToTResult(
            selected=selected,
            alternatives=[SQLCandidate.model_validate(c) for c in out.get("alternatives", [])],
            candidates=candidates,
            mappings=[SchemaMapping.model_validate(m) for m in out.get("mappings", [])],
            validations=out.get("validations", {}),
            escalation=out.get("escalation", ""),
            depth_reached=depth,
        )

    # ----------------------------------------------------------------- stage 1: mappings
    def _allowed_targets(self) -> set[str]:
        targets = set()
        for table in self._job["context"].tables:
            base = f"{table.schema_name}.{table.name}".lower()
            targets.add(base)
            targets |= {f"{base}.{c.name.lower()}" for c in table.columns}
        return targets

    def _propose_mappings(self, state: ToTState) -> ToTState:
        job = self._job
        proposals = self.agent.propose_mappings(
            app_name=job["app_name"], dialect=job["adapter"], requirement=job["requirement"],
            context_text=job["context_text"], feedback=job["feedback"], k=self.tot.mapping_beam,
        )
        allowed = self._allowed_targets()
        mappings, seen = [], set()
        for index, proposal in enumerate(proposals.mappings[: self.tot.mapping_beam], start=1):
            mapping_id = f"m{index}"
            bad = [t.target for t in proposal.terms if t.target.lower() not in allowed]
            key = tuple(sorted((t.term.lower(), t.target.lower()) for t in proposal.terms))
            if bad or not proposal.terms:
                log_event(Event.TOT_CANDIDATE_PRUNED, f"mapping {mapping_id} uses objects outside the context: {bad}",
                          outcome="warn", candidate_id=mapping_id, stage="mapping", depth=1)
                continue
            if key in seen:
                continue
            seen.add(key)
            mapping = SchemaMapping(
                mapping_id=mapping_id, terms={t.term: t.target for t in proposal.terms},
                rationale=proposal.rationale, evidence_ids=re.findall(r"\[([^\]\s]+)\]", proposal.rationale),
            )
            mappings.append(mapping.model_dump())
            log_event(Event.TOT_MAPPING_GENERATED, f"mapping {mapping_id}", candidate_id=mapping_id,
                      terms=mapping.terms, depth=1)
        if not mappings:
            return {"mappings": [], "escalation": "No mapping of the request to the available schema passed the checks."}
        return {"mappings": mappings}

    # ----------------------------------------------------------------- stage 2: drafts
    def _draft_sql(self, state: ToTState) -> ToTState:
        job = self._job
        candidates, seen = [], set()
        for mapping in state["mappings"]:
            drafts = self.agent.draft(
                app_name=job["app_name"], dialect=job["adapter"], requirement=job["requirement"],
                mapping=mapping, context_text=job["context_text"], feedback=job["feedback"],
                n=self.tot.drafts_per_mapping,
            )
            for index, draft in enumerate(drafts.drafts[: self.tot.drafts_per_mapping], start=1):
                sql = clean_sql(draft.sql)
                if not sql:
                    continue
                key = _normalise(sql, job["dialect"])
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(SQLCandidate(
                    candidate_id=f"{mapping['mapping_id']}-d{index}", mapping_id=mapping["mapping_id"], sql=sql,
                    dialect=job["adapter"], rationale=draft.rationale, assumptions=draft.assumptions, stage="draft",
                ).model_dump())
        return {"candidates": candidates}

    # ----------------------------------------------------------------- stage 3: hard gates
    def _hard_check(self, state: ToTState) -> ToTState:
        candidates = [dict(c) for c in state["candidates"]]
        validations = dict(state.get("validations", {}))
        for candidate in candidates:
            if "validation" in candidate["hard_checks"]:
                continue
            validated = self.gateway.validate(candidate["sql"])
            validations[candidate["candidate_id"]] = validated.result.model_dump()
            candidate["hard_checks"]["validation"] = validated.passed
            if not validated.passed:
                candidate.update(pruned=True, prune_reason="; ".join(validated.result.messages))
            else:
                try:
                    self.gateway.explain(candidate["sql"])
                    candidate["hard_checks"]["explain"] = True
                except ReportBoxError as error:
                    candidate["hard_checks"]["explain"] = False
                    candidate.update(pruned=True, prune_reason=f"{error.code}: {error.message}")
            if candidate["pruned"]:
                log_event(Event.TOT_CANDIDATE_PRUNED, candidate["prune_reason"][:300], outcome="warn",
                          candidate_id=candidate["candidate_id"], stage="hard_check", depth=3)
        return {"candidates": candidates, "validations": validations}

    def _after_check(self, state: ToTState) -> str:
        failed = [c for c in state["candidates"] if c["pruned"] and c["stage"] == "draft"]
        alive = [c for c in state["candidates"] if not c["pruned"]]
        if failed and not state.get("repaired") and self.tot.max_depth >= 5:
            return "repair"
        return "soft_score" if alive else "select"

    # ----------------------------------------------------------------- depth 5: repair
    def _repair(self, state: ToTState) -> ToTState:
        job = self._job
        candidates = list(state["candidates"])
        failed = [c for c in candidates if c["pruned"] and c["stage"] == "draft"][: self.tot.beam_width]
        for original in failed:
            draft = self.agent.repair(dialect=job["adapter"], requirement=job["requirement"],
                                      context_text=job["context_text"], sql=original["sql"],
                                      errors=[original["prune_reason"]])
            sql = clean_sql(draft.sql)
            if not sql or _normalise(sql, job["dialect"]) == _normalise(original["sql"], job["dialect"]):
                continue
            candidates.append(SQLCandidate(
                candidate_id=f"{original['candidate_id']}-r", mapping_id=original["mapping_id"], sql=sql,
                dialect=job["adapter"], rationale=draft.rationale, assumptions=draft.assumptions, stage="repair",
            ).model_dump())
        return {"candidates": candidates, "repaired": True}

    # ----------------------------------------------------------------- stage 4: soft scores
    def _soft_score(self, state: ToTState) -> ToTState:
        job = self._job
        weights = self.tot.weights
        candidates = [dict(c) for c in state["candidates"]]
        alive = [SQLCandidate.model_validate(c) for c in candidates if not c["pruned"]]
        semantic: dict[str, float] = {}
        reasons: dict[str, str] = {}
        if self.tot.max_depth >= 4 and alive:
            scores = self.agent.score(requirement=job["requirement"], context_text=job["context_text"], candidates=alive)
            semantic = {s.candidate_id: s.semantic for s in scores.scores}
            reasons = {s.candidate_id: s.reason for s in scores.scores}
        for candidate in candidates:
            if candidate["pruned"]:
                continue
            columns = state["validations"].get(candidate["candidate_id"], {}).get("columns", [])
            parts = {
                "semantic": semantic.get(candidate["candidate_id"], 0.0 if self.tot.max_depth >= 4 else 0.5),
                "evidence": evidence_coverage(columns, job["context"]),
                "simplicity": simplicity(candidate["sql"], job["dialect"]),
            }
            candidate["soft_scores"] = parts
            candidate["total_score"] = round(
                weights.semantic * parts["semantic"] + weights.evidence * parts["evidence"]
                + weights.simplicity * parts["simplicity"], 4)
            if reasons.get(candidate["candidate_id"]):
                candidate["rationale"] = f"{candidate['rationale']} | judge: {reasons[candidate['candidate_id']]}".strip(" |")
            log_event(Event.TOT_CANDIDATE_SCORED, f"{candidate['candidate_id']} scored {candidate['total_score']}",
                      candidate_id=candidate["candidate_id"], score=candidate["total_score"], parts=parts, depth=4)
        return {"candidates": candidates}

    # ----------------------------------------------------------------- selection
    def _select(self, state: ToTState) -> ToTState:
        alive = sorted((c for c in state.get("candidates", []) if not c["pruned"]),
                       key=lambda c: (-c["total_score"], c["candidate_id"]))
        beam = alive[: self.tot.beam_width]
        if not beam:
            reason = state.get("escalation") or "No SQL candidate passed validation, even after repair."
            log_event(Event.TOT_ESCALATED, reason, outcome="warn", candidates=len(state.get("candidates", [])))
            return {"selected": None, "alternatives": [], "escalation": reason}
        best = beam[0]
        if best["total_score"] < self.tot.min_score:
            reason = (f"Best SQL candidate scored {best['total_score']:.2f}, below the minimum "
                      f"{self.tot.min_score:.2f}; the request may need clarification.")
            log_event(Event.TOT_ESCALATED, reason, outcome="warn", candidate_id=best["candidate_id"])
            return {"selected": None, "alternatives": beam, "escalation": reason}
        log_event(Event.SQL_CANDIDATES_GENERATED, f"selected {best['candidate_id']} ({best['total_score']})",
                  candidate_id=best["candidate_id"], score=best["total_score"],
                  candidates=len(state["candidates"]), alive=len(alive), sql_hash=best["sql_hash"][:12])
        return {"selected": best, "alternatives": beam[1:]}
