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
      execute (MCP; server re-checks approval, hash and validation) ─► END
                                    (Phase 5 continues: visualize → verify → approve report)

Every node is wrapped in @step (duration + error code in the logs); approvals and
refusals are audited. Short-term memory is the checkpointed state per request_id.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..agents import interpret
from ..agents.sql_generator import SQLGeneratorAgent, clean_sql
from ..audit import audit_event
from ..config import get_config
from ..contracts import (
    Approval,
    Evidence,
    QueryResult,
    Requirement,
    RunMetadata,
    SQLCandidate,
    SQLContext,
)
from ..observability import Event, ReportBoxError, log_event, new_request_id, request_context, step
from ..rag import build_context, render_context
from .state import STAGES, WorkflowState, WorkflowStatus
from .tot import TreeOfThought

LLM_AGENTS = ("interpreter", "sql_generator", "sql_judge")
WORKFLOW_PROMPTS = ("interpreter.parse", "sql_generator.mapping", "sql_generator.draft",
                    "sql_generator.repair", "sql_judge.score")


def _dump(items: list[Any]) -> list[dict]:
    return [item.model_dump(mode="json") for item in items]


class ReportWorkflow:
    def __init__(self, *, retriever: Any = None, gateway: Any = None, agent: SQLGeneratorAgent | None = None,
                 interpreter_llm: Any = None, checkpointer: Any = None, config: Any = None) -> None:
        self.config = config or get_config()
        self._retriever = retriever
        self._gateway = gateway
        self._agent = agent
        self._interpreter_llm = interpreter_llm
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
        for name in ("interpret", "clarify", "refuse", "ground", "generate_sql", "approve_sql", "execute", "escalate"):
            graph.add_node(name, getattr(self, f"_node_{name}"))
        graph.add_edge(START, "interpret")
        route = lambda state: state["decision"]  # noqa: E731
        graph.add_conditional_edges("interpret", route, ["refuse", "clarify", "escalate", "ground"])
        graph.add_edge("clarify", "interpret")
        graph.add_edge("refuse", END)
        graph.add_conditional_edges("ground", route, ["clarify", "escalate", "generate_sql"])
        graph.add_conditional_edges("generate_sql", route, ["approve_sql", "escalate"])
        graph.add_conditional_edges("approve_sql", route, ["approve_sql", "generate_sql", "execute", "escalate", END])
        graph.add_edge("execute", END)
        graph.add_conditional_edges("escalate", route, ["interpret", END])
        return graph

    # ----------------------------------------------------------------- nodes
    @step("interpret", agent="interpreter")
    def _node_interpret(self, state: WorkflowState) -> dict:
        clarifications = state.get("clarifications", {})
        query = " ".join([state["request_text"], *clarifications.values()])
        evidence = self.retriever.search(query)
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
                                min_score=rag.min_score)
        update: dict[str, Any] = {"evidence": _dump(evidence), "context": context.model_dump(mode="json"),
                                  "context_text": render_context(context)}
        blocking = [c for c in context.conflicts
                    if c.startswith(("no knowledge evidence", "weak evidence")) or "NOT DEFINED" in c]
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
        return update

    def _approval_payload(self, state: WorkflowState) -> dict:
        selected = SQLCandidate.model_validate(state["selected"])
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
            "alternatives": [{"candidate_id": a["candidate_id"], "sql": a["sql"], "score": a["total_score"]}
                             for a in state.get("alternatives", [])],
            "note": state.get("approval_note", ""),
            "requirement": state["requirement"],
        }

    @step("approve_sql")
    def _node_approve_sql(self, state: WorkflowState) -> dict:
        response = interrupt(self._approval_payload(state))
        if isinstance(response, str):
            response = {"decision": response}
        decision = str(response.get("decision", "")).lower()
        actor = str(response.get("actor", "requester"))
        comment = str(response.get("comment", ""))
        selected = SQLCandidate.model_validate(state["selected"])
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
                        pii_columns=validation.get("pii_columns", []), comment=comment)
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
            return {"decision": "generate_sql", "approvals": approvals, "rejection_rounds": rounds, "feedback": feedback}

        if decision == "cancel":
            record("reject", selected.sql_hash)
            log_event(Event.REQUEST_CLOSED, f"cancelled by {actor}", outcome="warn", status="cancelled")
            return {"decision": END, "status": "cancelled", "message": "Cancelled by the reviewer.", "approvals": approvals}

        return {"decision": "approve_sql", "approval_note": f"Unknown decision '{decision}'. "
                                                            "Use approve, edit, choose, reject or cancel."}

    @step("execute")
    def _node_execute(self, state: WorkflowState) -> dict:
        selected = SQLCandidate.model_validate(state["selected"])
        try:
            result: QueryResult = self.gateway.execute(
                sql=selected.sql, sql_hash=selected.sql_hash, approval_ref=state["approval_ref"],
                max_rows=self.gateway.profile.preview_rows,
            )
        except ReportBoxError as error:
            return {"status": "failed", "error_code": error.code,
                    "message": f"Execution failed: [{error.code}] {error.message}"}
        return {"status": "executed", "result": result.model_dump(mode="json"),
                "message": f"{result.row_count} rows{' (truncated)' if result.truncated else ''}"}

    @step("escalate")
    def _node_escalate(self, state: WorkflowState) -> dict:
        reason = state.get("escalation", "The request needs human attention.")
        log_event(Event.TOT_ESCALATED if state.get("candidates") else Event.REQUEST_CLOSED, reason[:300],
                  outcome="warn", status="escalated")
        response = interrupt({"kind": "escalation", "reason": reason, "options": ["rephrase", "cancel"]})
        if isinstance(response, str):
            response = {"action": "rephrase", "text": response} if response not in ("cancel", "") else {"action": "cancel"}
        if response.get("action") == "rephrase" and str(response.get("text", "")).strip():
            return {"decision": "interpret", "request_text": str(response["text"]).strip(),
                    "clarification_rounds": 0, "rejection_rounds": 0, "feedback": "", "escalation": ""}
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
              document: dict | None = None, request_id: str | None = None) -> WorkflowStatus:
        request_id = request_id or new_request_id()
        with request_context(request_id, self.config.app.app_id):
            meta = self._run_meta(request_id)
            log_event(Event.REQUEST_RECEIVED, (title or request_text)[:120], source=source,
                      chars=len(request_text), **meta.model_dump(exclude={"request_id", "app_id"}))
            audit_event(Event.REQUEST_RECEIVED, source=source, title=title, chars=len(request_text),
                        document_sha256=(document or {}).get("sha256"), run_meta=meta.model_dump())
            initial: WorkflowState = {
                "request_id": request_id, "app_id": self.config.app.app_id, "title": title or "",
                "request_text": request_text, "source": source, "document": document,
                "run_meta": meta.model_dump(mode="json"), "clarifications": {}, "clarification_rounds": 0,
                "rejection_rounds": 0, "approvals": [], "status": "running",
            }
            self.graph.invoke(initial, self._cfg(request_id))
        return self.status(request_id)

    def resume(self, request_id: str, response: Any) -> WorkflowStatus:
        with request_context(request_id, self.config.app.app_id):
            if not self.status(request_id).waiting:
                raise ValueError(f"Request {request_id} is not waiting for input")
            self.graph.invoke(Command(resume=response), self._cfg(request_id))
        return self.status(request_id)

    def status(self, request_id: str) -> WorkflowStatus:
        snapshot = self.graph.get_state(self._cfg(request_id))
        values = dict(snapshot.values or {})
        interrupts = list(getattr(snapshot, "interrupts", ()) or ())
        if interrupts:
            payload = interrupts[0].value
            return WorkflowStatus(request_id, STAGES.get(payload.get("kind"), "waiting"), payload, values)
        return WorkflowStatus(request_id, values.get("status", "unknown"), None, values)
