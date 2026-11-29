"""Prototype report pipeline.

Phase 1: prompts come from versioned templates (prompts/default/legacy.*.yaml),
each step uses its own configured LLM profile, every step is logged with
duration, and audit records go to the append-only audit trail.
Phases 4-5 replace this module with the agents and the full LangGraph workflow.
"""
from typing import TypedDict

from langgraph.graph import END, StateGraph

from .audit import audit_event
from .config import get_config
from .database import database, sql_hash, validate_readonly_sql
from .llm import get_llm, json_object
from .models import BusinessRequirement, ExecutionPlan, ReportResult
from .observability import Event, log_event, step
from .rag import rag


class PipelineState(TypedDict, total=False):
    requirement: BusinessRequirement
    plan: ExecutionPlan
    context: str
    sql: str
    data: list[dict]
    report: dict
    approved: bool
    review_note: str
    error: str
    candidates: list[dict]
    sql_candidates: list[str]
    verification: dict


def _candidate_count() -> int:
    tot = get_config().settings.tot
    return tot.mapping_beam


class ReportPipeline:
    def __init__(self) -> None:
        graph = StateGraph(PipelineState)
        graph.add_node("plan", self.plan)
        graph.add_node("retrieve", self.retrieve)
        graph.add_node("generate_sql", self.generate_sql)
        graph.set_entry_point("plan")
        graph.add_edge("plan", "retrieve")
        graph.add_edge("retrieve", "generate_sql")
        graph.add_edge("generate_sql", END)
        self.graph = graph.compile()

    @property
    def app_name(self) -> str:
        return get_config().app.display_name

    @step("plan", agent="interpreter")
    def plan(self, state: PipelineState) -> PipelineState:
        requirement = state["requirement"]
        result = json_object(get_llm("interpreter").run_prompt(
            "legacy.plan",
            app_name=self.app_name,
            title=requirement.title,
            description=requirement.description,
        ))
        plan = ExecutionPlan(
            objective=result["objective"],
            dimensions=result.get("dimensions", []),
            measures=result.get("measures", []),
            filters=result.get("filters", []),
            chart_type=result.get("chart_type", "table"),
        )
        return {"plan": plan}

    @step("retrieve")
    def retrieve(self, state: PipelineState) -> PipelineState:
        plan = state["plan"]
        hits = rag.retrieve(plan.objective)
        evidence = []
        for index, hit in enumerate(hits, start=1):
            metadata = hit.get("metadata") or {}
            source = metadata.get("source", "unknown")
            evidence.append(
                f"[evidence-{index}] source={source} distance={hit.get('distance', 'n/a')}\n"
                f"{hit['text']}"
            )
        log_event(
            Event.RAG_RETRIEVED, f"{len(hits)} evidence chunks",
            sources=[(hit.get("metadata") or {}).get("source") for hit in hits],
        )
        context = "\n\n".join(evidence)
        schema = database.schema()
        return {"context": f"{context}\n\nDATABASE SCHEMA:\n{schema}"}

    @step("generate_sql", agent="sql_generator")
    def generate_sql(self, state: PipelineState) -> PipelineState:
        plan = state["plan"]
        llm = get_llm("sql_generator")
        candidates: list[dict] = []
        sql_candidates: list[str] = []
        for index in range(_candidate_count()):
            result = llm.run_prompt(
                "legacy.sql_draft",
                app_name=self.app_name,
                dialect=database.dialect,
                plan=plan.__dict__,
                context=state["context"],
                candidate_index=index + 1,
            )
            sql = result.strip().removeprefix("```sql").removesuffix("```").strip()
            candidate: dict = {"candidate_id": f"candidate-{index + 1}", "sql": sql}
            try:
                validate_readonly_sql(sql)
                candidate["pass"] = True
                candidate["score"] = 100 - index * 10
                candidate["pruning_reason"] = ""
                sql_candidates.append(sql)
            except ValueError as error:
                candidate["pass"] = False
                candidate["score"] = 0
                candidate["pruning_reason"] = str(error)
                log_event(
                    Event.TOT_CANDIDATE_PRUNED, str(error), outcome="warn",
                    candidate_id=candidate["candidate_id"],
                )
            candidates.append(candidate)

        passing = [candidate for candidate in candidates if candidate["pass"]]
        if not passing:
            audit_event(
                Event.SQL_CANDIDATES_REJECTED, outcome="fail",
                request_title=state["requirement"].title, candidate_count=len(candidates),
            )
            return {"candidates": candidates, "sql_candidates": [], "sql": "", "error": "No safe SQL candidate passed validation"}
        selected = max(passing, key=lambda candidate: candidate["score"])
        audit_event(
            Event.SQL_CANDIDATES_GENERATED,
            request_title=state["requirement"].title,
            candidate_count=len(candidates),
            selected_candidate=selected["candidate_id"],
            sql_hash=sql_hash(selected["sql"]),
        )
        return {"candidates": candidates, "sql_candidates": sql_candidates, "sql": selected["sql"]}

    @step("develop_report", agent="visualizer")
    def develop_report(self, state: PipelineState) -> PipelineState:
        result = json_object(get_llm("visualizer").run_prompt(
            "legacy.report_develop",
            requirement=state["requirement"].__dict__,
            plan=state["plan"].__dict__,
            data=state["data"][:100],
        ))
        return {"report": result}

    @step("review_report", agent="report_reviewer")
    def review_report(self, state: PipelineState) -> PipelineState:
        result = json_object(get_llm("report_reviewer").run_prompt(
            "legacy.report_review",
            report=state["report"],
            row_count=len(state["data"]),
        ))
        data = state["data"]
        verification = self._verify_report_data(state["report"], data)
        approved = bool(result.get("approved")) and verification["passed"]
        note = str(result.get("review_note", "")).strip()
        if not verification["passed"]:
            note = " ".join([note, "Independent data verification failed: " + "; ".join(verification["issues"])]).strip()
        log_event(
            Event.VERIFIER_PASSED if verification["passed"] else Event.VERIFIER_FAILED,
            "; ".join(verification["issues"]) or "deterministic checks passed",
            outcome="ok" if verification["passed"] else "fail",
            row_count=verification["row_count"],
        )
        return {"approved": approved, "review_note": note, "verification": verification}

    def _verify_report_data(self, report: dict, data: list[dict]) -> dict:
        issues = []
        if not data:
            issues.append("query returned no rows")
        if not report.get("title"):
            issues.append("report title is missing")
        if not report.get("summary"):
            issues.append("report summary is missing")
        row_count = len(data)
        if row_count > database.profile.preview_rows:
            issues.append("returned row count exceeds preview limit")
        return {
            "passed": not issues,
            "row_count": row_count,
            "issues": issues,
            "method": "deterministic row/title/summary checks",
        }

    def run(self, requirement: BusinessRequirement) -> ReportResult:
        output = self.graph.invoke({"requirement": requirement})
        if output.get("error"):
            raise RuntimeError(output["error"])
        return ReportResult(
            requirement=requirement,
            plan=output["plan"],
            sql=output.get("sql", ""),
            data=output.get("data", []),
            report=output.get("report", {}),
            approved=output.get("approved", False),
            review_note=output.get("review_note", ""),
            candidates=output.get("candidates", []),
            context=output.get("context", ""),
        )

    def approve_sql(self, result: ReportResult, actor: str = "requester") -> ReportResult:
        validate_readonly_sql(result.sql)
        result.sql_hash = sql_hash(result.sql)
        result.sql_approved = True
        result.sql_approval_actor = actor
        audit_event(
            Event.APPROVAL_SQL_GRANTED, actor=actor,
            request_title=result.requirement.title, sql_hash=result.sql_hash,
        )
        log_event(Event.APPROVAL_SQL_GRANTED, f"SQL approved by {actor}", sql_hash=result.sql_hash[:12])
        return self.execute_approved(result)

    @step("execute")
    def execute_approved(self, result: ReportResult) -> ReportResult:
        if not result.sql_approved:
            raise RuntimeError("SQL execution blocked: explicit SQL approval is required")
        validate_readonly_sql(result.sql)
        exact_hash = sql_hash(result.sql)
        if exact_hash != result.sql_hash:
            raise RuntimeError("SQL changed after approval; reapproval is required")
        try:
            result.data = database.execute(result.sql, limit=database.profile.preview_rows)
        except Exception as error:
            audit_event(
                Event.DB_FAILED, outcome="fail",
                request_title=result.requirement.title, sql_hash=exact_hash, error=str(error),
            )
            raise

        audit_event(
            Event.DB_EXECUTED,
            request_title=result.requirement.title, sql_hash=exact_hash, row_count=len(result.data),
        )
        log_event(Event.DB_EXECUTED, f"{len(result.data)} rows", adapter=database.dialect,
                  sql_hash=exact_hash[:12], row_count=len(result.data))

        review_state: PipelineState = {
            "requirement": result.requirement,
            "plan": result.plan,
            "context": result.context,
            "sql": result.sql,
            "data": result.data,
        }
        developed = self.develop_report(review_state)
        review_state.update(developed)
        reviewed = self.review_report(review_state)
        result.report = review_state["report"]
        result.approved = bool(reviewed["approved"])
        result.review_note = str(reviewed["review_note"])
        result.verification = reviewed["verification"]
        audit_event(
            Event.VERIFIER_PASSED if result.verification.get("passed") else Event.VERIFIER_FAILED,
            outcome="ok" if result.verification.get("passed") else "fail",
            request_title=result.requirement.title, sql_hash=exact_hash,
            approved=result.approved, verification=result.verification,
        )
        return result

    def approve_report(self, result: ReportResult, actor: str = "requester") -> ReportResult:
        if not result.sql_approved:
            raise RuntimeError("Final approval blocked: SQL approval is required")
        if not result.approved or not result.verification.get("passed"):
            raise RuntimeError("Final approval blocked: report verification failed")
        result.final_approval_actor = actor
        audit_event(
            Event.APPROVAL_REPORT_GRANTED, actor=actor,
            request_title=result.requirement.title, sql_hash=result.sql_hash,
            report_title=result.report.get("title", ""),
        )
        log_event(Event.APPROVAL_REPORT_GRANTED, f"Report approved by {actor}")
        return result
