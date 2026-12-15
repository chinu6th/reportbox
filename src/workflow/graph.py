"""DEV/UAT report-authoring workflow (LangGraph state machine).

    interpret ──(write)────────────► refuse ─► END
        │ ├──(ambiguous)─► clarify ─┐ (interrupt: user answers)
        │ └──(undefined)─► escalate ◄┼─────────────── (interrupt: rephrase / cancel)
        ▼                            │
      ground (retrieve + context) ───┘ (ambiguous → clarify, weak/undefined → escalate)
        ▼
      generate_sql (Tree-of-Thought subgraph) ──(no good candidate)─► escalate
        ▼
      approve_sql (interrupt: approve / edit / choose / reject / cancel)
        │  edit/choose → validate → approve_sql again;  reject → generate_sql (with feedback)
        ▼
      execute (MCP; server re-checks approval, hash and validation; PII result columns masked)
        ▼
      visualize (Agent C: chart + narrative) ◄─┐
        ▼                                      │ failed checks as feedback (max workflow.max_fix_loops)
      verify (Agent D, deterministic) ─────────┘ ──(still failing)─► escalate
        ▼
      approve_report (interrupt: approve / reject [report → visualize, sql → generate_sql] / cancel)
        ▼
      deliver (gate: verified + SQL approval hash + report approval hash) ─► PDF / CSV / XLSX ─► END

Every node is wrapped in @step (duration + error code in the logs); approvals and
refusals are audited. Short-term memory is the checkpointed state per request_id.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from ..agents import interpret, verify, visualize
from ..agents.sql_generator import SQLGeneratorAgent, clean_sql
from ..agents.interpreter import search_document
from ..audit import audit_event
from ..auth import check_not_own_request
from ..config import get_config
from ..config.vocabulary import domain_vocabulary
from ..contracts import (
    Approval,
    QueryResult,
    ReportSpec,
    Requirement,
    RunMetadata,
    SQLCandidate,
    SQLContext,
    VerificationResult,
    report_hash,
)
from ..observability import Event, ReportBoxError, log_event, new_request_id, request_context, step
from ..observability.errors import APPROVAL_HASH
from ..rag import build_context, render_context
from ..reporting import ReportPackage, deliver, mask_rows, render_charts
from .advice import diagnose
from .confidence import confidence_scores
from .state import STAGES, WorkflowState, WorkflowStatus
from .tot import TreeOfThought

LLM_AGENTS = ("interpreter", "sql_generator", "sql_judge", "visualizer")
WORKFLOW_PROMPTS = ("interpreter.parse", "sql_generator.mapping", "sql_generator.draft",
                    "sql_generator.repair", "sql_judge.score", "visualizer.spec")
REPORT_RESET = {"report": None, "plotted": None, "extra_plotted": [], "chart_path": "", "chart_paths": [],
                "verification": None, "report_hash": "",
                "report_feedback": "", "fix_rounds": 0}


class NoRetriever:
    """Retrieval switched off (evaluation baseline): no evidence, no index."""

    index_version = None

    def search(self, query: str, top_k: int | None = None) -> list:
        return []


def _selected(state: dict) -> SQLCandidate:
    """The SQL under review. Its text must still match its hash (a tampered checkpoint fails closed)."""
    try:
        return SQLCandidate.model_validate(state["selected"])
    except ValidationError:
        raise ReportBoxError(APPROVAL_HASH, "The selected SQL no longer matches its hash; nothing was run") from None


def _dump(items: list[Any]) -> list[dict]:
    return [item.model_dump(mode="json") for item in items]


class ReportWorkflow:
    def __init__(self, *, retriever: Any = None, gateway: Any = None, agent: SQLGeneratorAgent | None = None,
                 interpreter_llm: Any = None, visualizer_llm: Any = None, checkpointer: Any = None,
                 config: Any = None, use_rag: bool = True) -> None:
        self.config = config or get_config()
        # use_rag=False is the evaluation baseline (eval/run_eval.py --no-rag): no retrieval, the SQL
        # generator sees the whole schema only. Not meant for normal use.
        self.use_rag = use_rag
        if not use_rag:
            retriever = NoRetriever()
        self._retriever = retriever
        self._gateway = gateway
        self._agent = agent
        self._interpreter_llm = interpreter_llm
        self._visualizer_llm = visualizer_llm
        self.graph = self._build().compile(checkpointer=checkpointer or MemorySaver())

    # ----------------------------------------------------------------- dependencies (lazy)
    @property
    def retriever(self) -> Any:
        if self._retriever is None:
            from ..rag import get_retriever

            self._retriever = get_retriever()
        return self._retriever

    @property
    def gateway(self) -> Any:
        if self._gateway is None:
            from ..db import get_gateway

            self._gateway = get_gateway()
        return self._gateway

    def _tot(self) -> TreeOfThought:
        return TreeOfThought(self.gateway, self.config, self._agent)

    # ----------------------------------------------------------------- graph
    def _build(self) -> StateGraph:
        graph = StateGraph(WorkflowState)
        for name in ("interpret", "clarify", "refuse", "ground", "generate_sql", "approve_sql", "execute",
                     "visualize", "verify", "approve_report", "deliver", "escalate"):
            graph.add_node(name, getattr(self, f"_node_{name}"))
        graph.add_edge(START, "interpret")
        route = lambda state: state["decision"]  # noqa: E731
        graph.add_conditional_edges("interpret", route, ["refuse", "clarify", "escalate", "ground"])
        graph.add_edge("clarify", "interpret")
        graph.add_edge("refuse", END)
        graph.add_conditional_edges("ground", route, ["clarify", "escalate", "generate_sql"])
        graph.add_conditional_edges("generate_sql", route, ["approve_sql", "escalate"])
        graph.add_conditional_edges("approve_sql", route, ["approve_sql", "generate_sql", "execute", "escalate", END])
        graph.add_conditional_edges("execute", route, ["visualize", END])
        graph.add_conditional_edges("visualize", route, ["verify", "escalate"])
        graph.add_conditional_edges("verify", route, ["visualize", "approve_report", "escalate"])
        graph.add_conditional_edges("approve_report", route,
                                    ["approve_report", "visualize", "generate_sql", "deliver", "escalate", END])
        graph.add_edge("deliver", END)
        graph.add_conditional_edges("escalate", route, ["interpret", END])
        return graph

    # ----------------------------------------------------------------- nodes
    @step("interpret", agent="interpreter")
    def _node_interpret(self, state: WorkflowState) -> dict:
        clarifications = state.get("clarifications", {})
        query = " ".join([state["request_text"], *clarifications.values()])
        # Agent A needs definitions (glossary, metrics, data model), not SQL examples: a retrieved sample
        # query made it copy the sample's measures and groupings instead of the request's (evaluation, Phase 8).
        top_k = self.config.settings.rag.top_k
        if state.get("source") == "document":
            # a BRD names several metrics and dimensions: search it part by part and keep more evidence
            evidence = search_document(self.retriever, query, top_k=top_k * 3, exclude=("sample_query",))
        else:
            evidence = [e for e in self.retriever.search(query, top_k=top_k * 2) if e.doc_type != "sample_query"][:top_k]
        requirement, interpreted = interpret(
            state["request_text"], clarifications=clarifications, evidence=evidence,
            request_id=state["request_id"], app_id=state["app_id"], app_name=self.config.app.display_name,
            source=state.get("source", "prompt"), llm=self._interpreter_llm,
        )
        update: dict[str, Any] = {
            "requirement": requirement.model_dump(mode="json"),
            "interpretation": interpreted.model_dump(mode="json"),
            "interpret_evidence": _dump(evidence),
            "title": state.get("title") or requirement.title,
            "pending_questions": [],
        }
        rounds = state.get("clarification_rounds", 0)
        if requirement.is_write_request:
            update["decision"] = "refuse"
        elif requirement.undefined_terms:
            update["decision"] = "escalate"
            update["escalation"] = (
                f"No approved definition exists for: {', '.join(requirement.undefined_terms)}. "
                "A formula will not be invented. Ask the data owner for a definition, or rephrase the request."
            )
        elif requirement.ambiguities and rounds < self.config.settings.workflow.max_clarification_rounds:
            update.update(decision="clarify", pending_questions=requirement.ambiguities)
        elif requirement.ambiguities:
            update.update(decision="escalate",
                          escalation=f"The request is still ambiguous after {rounds} clarification round(s): "
                                     + "; ".join(requirement.ambiguities))
        else:
            update["decision"] = "ground"
        return update

    @step("clarify")
    def _node_clarify(self, state: WorkflowState) -> dict:
        questions = state.get("pending_questions", [])
        answer = interrupt({"kind": "clarification", "questions": questions,
                            "round": state.get("clarification_rounds", 0) + 1})
        clarifications = dict(state.get("clarifications", {}))
        if isinstance(answer, dict):
            clarifications.update({str(k): str(v) for k, v in answer.items()})
        else:
            clarifications[" / ".join(questions) or "clarification"] = str(answer)
        log_event(Event.INTERPRETER_CLARIFICATION_REQUESTED, "clarification answered", questions=questions)
        return {"clarifications": clarifications,
                "clarification_rounds": state.get("clarification_rounds", 0) + 1}

    @step("refuse")
    def _node_refuse(self, state: WorkflowState) -> dict:
        reason = Requirement.model_validate(state["requirement"]).refusal_reason or \
            "This assistant only reads data; requests to change data are refused."
        audit_event(Event.REQUEST_CLOSED, outcome="refused", reason=reason, request_text_chars=len(state["request_text"]))
        log_event(Event.REQUEST_CLOSED, reason, outcome="warn", status="refused")
        return {"status": "refused", "message": reason}

    @step("ground")
    def _node_ground(self, state: WorkflowState) -> dict:
        requirement = Requirement.model_validate(state["requirement"])
        filters = [f"{f.field} {f.operator} {f.value}" for f in requirement.filters]
        period = requirement.time_scope.description if requirement.time_scope else ""
        query = " ".join([requirement.intent, *requirement.measures, *requirement.dimensions, *filters, period])
        evidence = self.retriever.search(query)
        rag = self.config.settings.rag
        gateway = self.gateway
        context = build_context(requirement, evidence, gateway.catalog(), dialect=gateway.adapter_name,
                                policy_version=gateway.policy.version, max_tokens=rag.max_context_tokens,
                                min_score=rag.min_score, full_schema_max_tables=rag.full_schema_max_tables)
        update: dict[str, Any] = {"evidence": _dump(evidence), "context": context.model_dump(mode="json"),
                                  "context_text": render_context(context)}
        blocking = [c for c in context.conflicts
                    if c.startswith(("no knowledge evidence", "weak evidence")) or "NOT DEFINED" in c]
        if not self.use_rag:
            blocking = []
        ambiguous = [c for c in context.conflicts if "AMBIGUOUS" in c]
        rounds = state.get("clarification_rounds", 0)
        if blocking:
            update.update(decision="escalate", escalation="Cannot ground this request in the knowledge base: "
                                                          + "; ".join(blocking))
        elif ambiguous and rounds < self.config.settings.workflow.max_clarification_rounds:
            update.update(decision="clarify",
                          pending_questions=[c.split(": ", 1)[-1].replace("AMBIGUOUS - ", "") for c in ambiguous])
        else:
            update["decision"] = "generate_sql"
        return update

    @step("generate_sql", agent="sql_generator")
    def _node_generate_sql(self, state: WorkflowState) -> dict:
        requirement = Requirement.model_validate(state["requirement"])
        context = SQLContext.model_validate(state["context"])
        try:
            result = self._tot().run(requirement, context, state["context_text"], state.get("feedback", ""))
        except ReportBoxError as error:
            return {"decision": "escalate", "escalation": f"SQL generation failed: [{error.code}] {error.message}",
                    "error_code": error.code}
        update: dict[str, Any] = {
            "candidates": _dump(result.candidates), "alternatives": _dump(result.alternatives),
            "validations": result.validations, "approval_note": "",
        }
        if result.selected is None:
            update.update(decision="escalate", escalation=result.escalation, selected=None)
        else:
            update.update(decision="approve_sql", selected=result.selected.model_dump(mode="json"))
            self._log_confidence({**state, **update}, result.selected)
        return update

    def _confidence(self, state: WorkflowState, selected: SQLCandidate) -> dict:
        return confidence_scores(state, selected, self.config.settings.confidence)

    def _log_confidence(self, state: WorkflowState, selected: SQLCandidate) -> dict:
        scores = self._confidence(state, selected)
        summary = ", ".join(f"{s['name']} " + ("-" if s["score"] is None else f"{s['score']:.0%}")
                            for s in scores.values())
        log_event(Event.SQL_CONFIDENCE, f"{selected.candidate_id}: {summary}", candidate_id=selected.candidate_id,
                  confidence={k: {"score": v["score"], "level": v["level"], "basis": v["basis"]}
                              for k, v in scores.items()})
        return scores

    def _approval_payload(self, state: WorkflowState) -> dict:
        selected = _selected(state)
        validation = state.get("validations", {}).get(selected.candidate_id, {})
        return {
            "kind": "sql_approval",
            "candidate_id": selected.candidate_id,
            "sql": selected.sql,
            "sql_hash": selected.sql_hash,
            "rationale": selected.rationale,
            "assumptions": selected.assumptions,
            "score": selected.total_score,
            "soft_scores": selected.soft_scores,
            "tables": validation.get("tables", []),
            "pii_columns": validation.get("pii_columns", []),
            "pii_output_columns": validation.get("pii_output_columns", []),
            "pii_masking": self.gateway.policy.pii_masking,
            "alternatives": [{"candidate_id": a["candidate_id"], "sql": a["sql"], "score": a["total_score"]}
                             for a in state.get("alternatives", [])],
            "note": state.get("approval_note", ""),
            "requirement": state["requirement"],
            "confidence": self._confidence(state, selected),
        }

    @step("approve_sql")
    def _node_approve_sql(self, state: WorkflowState) -> dict:
        response = interrupt(self._approval_payload(state))
        if isinstance(response, str):
            response = {"decision": response}
        decision = str(response.get("decision", "")).lower()
        actor = str(response.get("actor", "requester"))
        comment = str(response.get("comment", ""))
        selected = _selected(state)
        approvals = list(state.get("approvals", []))

        def record(kind_decision: str, artifact_hash: str) -> None:
            approvals.append(Approval(kind="sql", actor=actor, decision=kind_decision, comment=comment,
                                      artifact_hash=artifact_hash).model_dump(mode="json"))

        if decision == "approve":
            ref = f"APR-{state['request_id']}-{len(approvals) + 1}"
            record("approve", selected.sql_hash)
            validation = state.get("validations", {}).get(selected.candidate_id, {})
            audit_event(Event.APPROVAL_SQL_GRANTED, actor=actor, approval_ref=ref, sql_hash=selected.sql_hash,
                        candidate_id=selected.candidate_id, tables=validation.get("tables", []),
                        pii_columns=validation.get("pii_columns", []), comment=comment,
                        confidence={k: v["score"] for k, v in self._confidence(state, selected).items()})
            log_event(Event.APPROVAL_SQL_GRANTED, f"SQL approved by {actor}", approval_ref=ref,
                      sql_hash=selected.sql_hash[:12], candidate_id=selected.candidate_id)
            return {"decision": "execute", "approval_ref": ref, "approvals": approvals}

        if decision in ("edit", "choose"):
            if decision == "edit":
                sql = clean_sql(str(response.get("sql", "")))
                candidate = SQLCandidate(candidate_id=f"edit-{len(approvals) + 1}", sql=sql or " ",
                                         dialect=self.gateway.adapter_name, rationale="Edited by the reviewer", stage="edit")
            else:
                chosen = next((a for a in state.get("alternatives", [])
                               if a["candidate_id"] == response.get("candidate_id")), None)
                if chosen is None:
                    return {"decision": "approve_sql", "approval_note": f"Unknown alternative {response.get('candidate_id')}"}
                candidate = SQLCandidate.model_validate(chosen)
            validated = self.gateway.validate(candidate.sql)
            record(decision, candidate.sql_hash)
            audit_event(Event.APPROVAL_SQL_REJECTED, actor=actor, decision=decision, previous_sql_hash=selected.sql_hash,
                        new_sql_hash=candidate.sql_hash, new_sql_valid=validated.passed, comment=comment)
            log_event(Event.APPROVAL_SQL_REJECTED, f"{decision} by {actor}", outcome="warn",
                      new_sql_valid=validated.passed, sql_hash=candidate.sql_hash[:12])
            if not validated.passed:
                return {"decision": "approve_sql", "approvals": approvals,
                        "approval_note": "The edited SQL was rejected by validation: " + "; ".join(validated.result.messages)}
            candidate.hard_checks["validation"] = True
            validations = dict(state.get("validations", {}))
            validations[candidate.candidate_id] = validated.result.model_dump(mode="json")
            alternatives = [a for a in state.get("alternatives", []) if a["candidate_id"] != candidate.candidate_id]
            if decision == "choose":
                alternatives.append(selected.model_dump(mode="json"))
            self._log_confidence({**state, "validations": validations}, candidate)
            return {"decision": "approve_sql", "approvals": approvals, "selected": candidate.model_dump(mode="json"),
                    "validations": validations, "alternatives": alternatives,
                    "approval_note": "New SQL passed validation. It needs your approval before it runs."}

        if decision == "reject":
            rounds = state.get("rejection_rounds", 0) + 1
            record("reject", selected.sql_hash)
            audit_event(Event.APPROVAL_SQL_REJECTED, actor=actor, decision="reject", sql_hash=selected.sql_hash,
                        comment=comment, round=rounds)
            log_event(Event.APPROVAL_SQL_REJECTED, f"rejected by {actor}: {comment[:200]}", outcome="warn", round=rounds)
            if rounds > self.config.settings.workflow.max_sql_rejections:
                return {"decision": "escalate", "approvals": approvals, "rejection_rounds": rounds,
                        "escalation": f"The SQL was rejected {rounds} times. Please rephrase or clarify the request."}
            feedback = "\n".join(filter(None, [state.get("feedback", ""), f"Rejected SQL:\n{selected.sql}\nReason: {comment}"]))
            return {"decision": "generate_sql", "approvals": approvals, "rejection_rounds": rounds, "feedback": feedback,
                    **REPORT_RESET}

        if decision == "cancel":
            record("reject", selected.sql_hash)
            log_event(Event.REQUEST_CLOSED, f"cancelled by {actor}", outcome="warn", status="cancelled")
            return {"decision": END, "status": "cancelled", "message": "Cancelled by the reviewer.", "approvals": approvals}

        return {"decision": "approve_sql", "approval_note": f"Unknown decision '{decision}'. "
                                                            "Use approve, edit, choose, reject or cancel."}

    @step("execute")
    def _node_execute(self, state: WorkflowState) -> dict:
        selected = _selected(state)
        try:
            result: QueryResult = self.gateway.execute(
                sql=selected.sql, sql_hash=selected.sql_hash, approval_ref=state["approval_ref"],
                max_rows=self.gateway.profile.max_rows,  # the report needs the full dataset, not a preview
            )
        except ReportBoxError as error:
            return {"decision": END, "status": "failed", "error_code": error.code,
                    "message": f"Execution failed: [{error.code}] {error.message}"}
        data = result.model_dump(mode="json")
        policy = self.gateway.policy
        masked = state.get("validations", {}).get(selected.candidate_id, {}).get("pii_output_columns", [])
        masked = [c for c in masked if c in result.columns] if policy.pii_masking != "none" else []
        data["rows"] = mask_rows(data["rows"], masked, policy.pii_masking)
        return {"decision": "visualize", "status": "executed", "result": data, "masked_columns": masked,
                "fix_rounds": 0, "report_feedback": "",
                "message": f"{result.row_count} rows{' (truncated)' if result.truncated else ''}"}

    def _work_dir(self, state: WorkflowState) -> Path:
        return self.config.path(self.config.settings.paths.exports_dir) / state["app_id"] / state["request_id"]

    @step("visualize", agent="visualizer")
    def _node_visualize(self, state: WorkflowState) -> dict:
        settings = self.config.settings
        requirement = Requirement.model_validate(state["requirement"])
        try:
            spec = visualize(requirement, state["result"], app_name=self.config.app.display_name,
                             feedback=state.get("report_feedback", ""), sample_rows=settings.visualizer.sample_rows,
                             max_insights=settings.visualizer.max_insights, max_charts=settings.visualizer.max_charts,
                             llm=self._visualizer_llm)
        except ReportBoxError as error:
            return {"decision": "escalate", "error_code": error.code,
                    "escalation": f"Report drafting failed: [{error.code}] {error.message}"}
        version = state.get("fix_rounds", 0) + state.get("report_rejections", 0) + 1
        # a chart whose spec does not fit is not drawn (no crash); Agent D reports it
        paths, plotted = render_charts(spec.charts, state["result"]["rows"], self._work_dir(state),
                                       f"chart_v{version}", dpi=settings.delivery.chart_dpi)
        return {"decision": "verify", "report": spec.model_dump(mode="json"), "plotted": plotted[0],
                "extra_plotted": plotted[1:], "chart_path": str(paths[0]) if paths[0] else "",
                "chart_paths": [str(p) for p in paths if p]}

    @step("verify")
    def _node_verify(self, state: WorkflowState) -> dict:
        spec = ReportSpec.model_validate(state["report"])
        requirement = Requirement.model_validate(state["requirement"])
        context = " ".join([state["request_text"], *state.get("clarifications", {}).values()])
        verifier = self.config.settings.verifier
        outcome: VerificationResult = verify(
            spec, state["result"], plotted=state.get("plotted") or {}, extra_plotted=state.get("extra_plotted") or [],
            requirement=requirement,
            context_text=context, tolerance=verifier.numeric_tolerance,
        )
        update: dict[str, Any] = {"verification": outcome.model_dump(mode="json")}
        if outcome.passed:
            update.update(decision="approve_report", report_feedback="", approval_note="",
                          report_hash=report_hash(state["report"], state["selected"]["sql_hash"],
                                                  state["result"]["rows"]))
            return update
        rounds = state.get("fix_rounds", 0)
        if rounds < self.config.settings.workflow.max_fix_loops:
            feedback = "The verifier rejected the previous version:\n- " + "\n- ".join(outcome.issues)
            update.update(decision="visualize", fix_rounds=rounds + 1, report_feedback=feedback)
        else:
            update.update(decision="escalate",
                          escalation=f"The report still fails verification after {rounds} fix attempt(s): "
                                     + "; ".join(outcome.issues))
        return update

    def _report_payload(self, state: WorkflowState) -> dict:
        result = state["result"]
        return {
            "kind": "report_approval",
            "report": state["report"],
            "report_hash": state["report_hash"],
            "verification": state["verification"],
            "chart_path": state.get("chart_path", ""),
            "chart_paths": state.get("chart_paths") or ([state["chart_path"]] if state.get("chart_path") else []),
            "columns": result["columns"],
            "preview_rows": result["rows"][:20],
            "row_count": result["row_count"],
            "masked_columns": state.get("masked_columns", []),
            "sql": state["selected"]["sql"],
            "note": state.get("approval_note", ""),
        }

    @step("approve_report")
    def _node_approve_report(self, state: WorkflowState) -> dict:
        response = interrupt(self._report_payload(state))
        if isinstance(response, str):
            response = {"decision": response}
        decision = str(response.get("decision", "")).lower()
        actor = str(response.get("actor", "requester"))
        comment = str(response.get("comment", ""))
        approvals = list(state.get("approvals", []))
        digest = state["report_hash"]
        limits = self.config.settings.workflow

        if decision == "approve":
            approvals.append(Approval(kind="report", actor=actor, decision="approve", comment=comment,
                                      artifact_hash=digest).model_dump(mode="json"))
            audit_event(Event.APPROVAL_REPORT_GRANTED, actor=actor, report_hash=digest,
                        sql_hash=state["selected"]["sql_hash"], comment=comment,
                        checks=len(state["verification"]["checks"]))
            log_event(Event.APPROVAL_REPORT_GRANTED, f"report approved by {actor}", report_hash=digest[:12])
            return {"decision": "deliver", "approvals": approvals, "approval_note": ""}

        if decision == "reject":
            target = str(response.get("target", "report")).lower()
            approvals.append(Approval(kind="report", actor=actor, decision="reject", comment=comment,
                                      artifact_hash=digest).model_dump(mode="json"))
            audit_event(Event.APPROVAL_REPORT_REJECTED, actor=actor, report_hash=digest, target=target, comment=comment)
            log_event(Event.APPROVAL_REPORT_REJECTED, f"report rejected by {actor} ({target}): {comment[:200]}",
                      outcome="warn")
            if target == "sql":  # the data itself is wrong: regenerate the SQL with the comment as feedback
                rounds = state.get("rejection_rounds", 0) + 1
                if rounds > limits.max_sql_rejections:
                    return {"decision": "escalate", "approvals": approvals, "rejection_rounds": rounds,
                            "escalation": f"The SQL/data was rejected {rounds} times. Please rephrase the request."}
                feedback = "\n".join(filter(None, [
                    state.get("feedback", ""),
                    f"Rejected SQL (at report review):\n{state['selected']['sql']}\nReason: {comment}"]))
                return {"decision": "generate_sql", "approvals": approvals, "rejection_rounds": rounds,
                        "feedback": feedback, **REPORT_RESET}
            rejections = state.get("report_rejections", 0) + 1
            if rejections > limits.max_report_rejections:
                return {"decision": "escalate", "approvals": approvals, "report_rejections": rejections,
                        "escalation": f"The report was rejected {rejections} times. Please rephrase the request."}
            return {"decision": "visualize", "approvals": approvals, "report_rejections": rejections,
                    "fix_rounds": 0, "report_feedback": f"The reviewer rejected the previous version: {comment}"}

        if decision == "cancel":
            log_event(Event.REQUEST_CLOSED, f"cancelled by {actor} at report review", outcome="warn",
                      status="cancelled")
            return {"decision": END, "status": "cancelled", "message": "Cancelled by the reviewer."}

        return {"decision": "approve_report",
                "approval_note": f"Unknown decision '{decision}'. Use approve, reject (target report|sql) or cancel."}

    @step("deliver")
    def _node_deliver(self, state: WorkflowState) -> dict:
        selected = _selected(state)
        requirement = Requirement.model_validate(state["requirement"])
        result = state["result"]
        package = ReportPackage(
            app_id=state["app_id"], app_name=self.config.app.display_name, request_id=state["request_id"],
            request_text=state["request_text"], spec=ReportSpec.model_validate(state["report"]),
            columns=result["columns"], rows=result["rows"], sql=selected.sql, sql_hash=selected.sql_hash,
            verification=VerificationResult.model_validate(state["verification"]),
            approvals=[Approval.model_validate(a) for a in state.get("approvals", [])],
            run_meta=state.get("run_meta", {}), chart_path=state.get("chart_path") or None,
            extra_chart_paths=[Path(p) for p in (state.get("chart_paths") or []) if p != state.get("chart_path")],
            masked_columns=state.get("masked_columns", []), policy_version=self.gateway.policy.version,
            limit=requirement.limit, sort=[s.model_dump(mode="json") for s in requirement.sort],
            catalog_hash=state.get("validations", {}).get(selected.candidate_id, {}).get("catalog_hash", ""),
            dialect=self.gateway.dialect,
        )
        delivery = self.config.settings.delivery
        try:
            files = deliver(package, self._work_dir(state), formats=list(delivery.formats),
                            pdf_table_rows=delivery.pdf_table_rows)
        except ReportBoxError as error:
            log_event(Event.DELIVERY_EXPORTED, error.message, outcome="fail", error_code=error.code)
            audit_event(Event.REQUEST_CLOSED, outcome="delivery_blocked", error_code=error.code)
            return {"status": "failed", "error_code": error.code,
                    "message": f"Delivery blocked: [{error.code}] {error.message}"}
        audit_event(Event.DELIVERY_EXPORTED, report_hash=package.report_hash, sql_hash=package.sql_hash,
                    files=files, masked_columns=package.masked_columns)
        log_event(Event.DELIVERY_EXPORTED, ", ".join(f["format"] for f in files), files=[f["path"] for f in files])
        audit_event(Event.REQUEST_CLOSED, outcome="delivered", report_hash=package.report_hash)
        return {"status": "delivered", "deliverables": files,
                "message": "Delivered: " + ", ".join(f["path"] for f in files)}

    @step("escalate")
    def _node_escalate(self, state: WorkflowState) -> dict:
        reason = state.get("escalation", "The request needs human attention.")
        glossary = self.config.app.glossary_file
        diagnosis = diagnose(dict(state), glossary_file=str(self.config.path(glossary)) if glossary else None,
                             vocabulary=domain_vocabulary(self.config))
        log_event(Event.TOT_ESCALATED if state.get("candidates") else Event.REQUEST_CLOSED, reason[:300],
                  outcome="warn", status="escalated", problems=[p["kind"] for p in diagnosis["problems"]],
                  codes=sorted({c for p in diagnosis["problems"] for c in p["codes"]}))
        response = interrupt({"kind": "escalation", "reason": reason, "diagnosis": diagnosis,
                              "options": ["rephrase", "cancel"]})
        if isinstance(response, str):
            response = {"action": "rephrase", "text": response} if response not in ("cancel", "") else {"action": "cancel"}
        if response.get("action") == "rephrase" and str(response.get("text", "")).strip():
            # the SQL search on the new wording is told what made the earlier one fail
            return {"decision": "interpret", "request_text": str(response["text"]).strip(),
                    "clarification_rounds": 0, "rejection_rounds": 0, "report_rejections": 0,
                    "feedback": diagnosis["feedback"],
                    "escalation": "", **REPORT_RESET}
        audit_event(Event.REQUEST_CLOSED, outcome="escalated", reason=reason)
        return {"decision": END, "status": "cancelled", "message": f"Closed after escalation: {reason}"}

    # ----------------------------------------------------------------- API
    def _cfg(self, request_id: str) -> dict:
        return {"configurable": {"thread_id": request_id}, "recursion_limit": 60}

    def _run_meta(self, request_id: str) -> RunMetadata:
        from ..llm import get_prompt_registry

        versions = get_prompt_registry(self.config).versions()
        return RunMetadata(
            request_id=request_id, app_id=self.config.app.app_id, environment=self.config.settings.environment,
            adapter=self.gateway.adapter_name,
            prompt_versions={p: versions[p] for p in WORKFLOW_PROMPTS if p in versions},
            llm_profiles={a: f"{p.provider}:{p.model}" for a in LLM_AGENTS for p in [self.config.llm.for_agent(a)]},
            index_version=getattr(self.retriever, "index_version", None),
        )

    def start(self, request_text: str, *, title: str | None = None, source: str = "prompt",
              document: dict | None = None, request_id: str | None = None,
              requested_by: str | None = None) -> WorkflowStatus:
        request_id = request_id or new_request_id()
        requested_by = (requested_by or "").strip() or "requester"
        with request_context(request_id, self.config.app.app_id):
            meta = self._run_meta(request_id)
            log_event(Event.REQUEST_RECEIVED, (title or request_text)[:120], source=source,
                      chars=len(request_text), **meta.model_dump(exclude={"request_id", "app_id"}))
            audit_event(Event.REQUEST_RECEIVED, actor=requested_by, source=source, title=title, chars=len(request_text),
                        document_sha256=(document or {}).get("sha256"), run_meta=meta.model_dump())
            initial: WorkflowState = {
                "request_id": request_id, "app_id": self.config.app.app_id, "title": title or "",
                "request_text": request_text, "requested_by": requested_by, "source": source, "document": document,
                "run_meta": meta.model_dump(mode="json"), "clarifications": {}, "clarification_rounds": 0,
                "rejection_rounds": 0, "report_rejections": 0, "fix_rounds": 0, "approvals": [], "status": "running",
            }
            self.graph.invoke(initial, self._cfg(request_id))
        return self.status(request_id)

    def resume(self, request_id: str, response: Any) -> WorkflowStatus:
        with request_context(request_id, self.config.app.app_id):
            status = self.status(request_id)
            if not status.waiting:
                raise ValueError(f"Request {request_id} is not waiting for input")
            self._check_separation_of_duties(status, response)
            self.graph.invoke(Command(resume=response), self._cfg(request_id))
        return self.status(request_id)

    def _check_separation_of_duties(self, status: WorkflowStatus, response: Any) -> None:
        """With sign-in on, the person who started a request may not approve its SQL or its report."""
        auth = self.config.settings.auth
        if not (auth.enabled and auth.separate_duties and isinstance(response, dict)):
            return
        decision = response.get("decision")
        approving = ((status.stage == "awaiting_sql_approval" and decision in ("approve", "choose"))
                     or (status.stage == "awaiting_report_approval" and decision == "approve"))
        if not approving:
            return
        actor = str(response.get("actor") or "")
        try:
            check_not_own_request(actor, status.state.get("requested_by"))
        except ReportBoxError as error:
            audit_event(Event.AUTH_DENIED, actor=actor, outcome="fail", error_code=error.code, stage=status.stage)
            log_event(Event.AUTH_DENIED, error.message, outcome="fail", error_code=error.code)
            raise

    def open_requests(self) -> list[WorkflowStatus]:
        """Requests waiting for someone (clarification, approval, escalation), newest first.
        Lets an approver open a request that another person started in another session."""
        seen: set[str] = set()
        waiting: list[WorkflowStatus] = []
        for item in self.graph.checkpointer.list(None):
            request_id = item.config["configurable"]["thread_id"]
            if request_id in seen:
                continue
            seen.add(request_id)
            status = self.status(request_id)
            if status.waiting:
                waiting.append(status)
        return sorted(waiting, key=lambda s: s.request_id, reverse=True)

    def status(self, request_id: str) -> WorkflowStatus:
        snapshot = self.graph.get_state(self._cfg(request_id))
        values = dict(snapshot.values or {})
        interrupts = list(getattr(snapshot, "interrupts", ()) or ())
        if interrupts:
            payload = interrupts[0].value
            return WorkflowStatus(request_id, STAGES.get(payload.get("kind"), "waiting"), payload, values)
        return WorkflowStatus(request_id, values.get("status", "unknown"), None, values)
