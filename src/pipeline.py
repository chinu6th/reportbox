import json
import re
from typing import TypedDict

from langgraph.graph import END, StateGraph

from .database import append_audit, database, sql_hash, validate_readonly_sql
from .llm import LLM, json_object
from .models import BusinessRequirement, ExecutionPlan, ReportResult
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


class ReportPipeline:
    def __init__(self) -> None:
        self.llm = LLM()
        graph = StateGraph(PipelineState)
        graph.add_node("plan", self.plan)
        graph.add_node("retrieve", self.retrieve)
        graph.add_node("generate_sql", self.generate_sql)
        graph.set_entry_point("plan")
        graph.add_edge("plan", "retrieve")
        graph.add_edge("retrieve", "generate_sql")
        graph.add_edge("generate_sql", END)
        self.graph = graph.compile()

    def plan(self, state: PipelineState) -> PipelineState:
        requirement = state["requirement"]
        result = json_object(self.llm.run(
            "Convert the business requirement into JSON. Return only objective, "
            "dimensions, measures, filters, and chart_type.",
            json.dumps({
                "title": requirement.title,
                "description": requirement.description,
            }),
        ))
        plan = ExecutionPlan(
            objective=result["objective"],
            dimensions=result.get("dimensions", []),
            measures=result.get("measures", []),
            filters=result.get("filters", []),
            chart_type=result.get("chart_type", "table"),
        )
        return {"plan": plan}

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
        context = "\n\n".join(evidence)
        schema = database.schema()
        return {"context": f"{context}\n\nDATABASE SCHEMA:\n{schema}"}

    def generate_sql(self, state: PipelineState) -> PipelineState:
        plan = state["plan"]
        candidates: list[dict] = []
        sql_candidates: list[str] = []
        for index in range(3):
            result = self.llm.run(
                "Generate one alternative PostgreSQL SELECT or WITH query for the plan. "
                "Use only objects and columns supported by the supplied context. "
                "Never use DDL/DML, comments, SELECT INTO, or multi-statement SQL. "
                "Return only SQL without markdown.",
                json.dumps({
                    "plan": plan.__dict__,
                    "context": state["context"],
                    "candidate_index": index + 1,
                }),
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
            candidates.append(candidate)

        passing = [candidate for candidate in candidates if candidate["pass"]]
        if not passing:
            append_audit({
                "event": "sql_candidates_rejected",
                "request_title": state["requirement"].title,
                "candidate_count": len(candidates),
                "outcome": "blocked",
            })
            return {"candidates": candidates, "sql_candidates": [], "sql": "", "error": "No safe SQL candidate passed validation"}
        selected = max(passing, key=lambda candidate: candidate["score"])
        append_audit({
            "event": "sql_candidates_generated",
            "request_title": state["requirement"].title,
            "candidate_count": len(candidates),
            "selected_candidate": selected["candidate_id"],
            "sql_hash": sql_hash(selected["sql"]),
        })
        return {"candidates": candidates, "sql_candidates": sql_candidates, "sql": selected["sql"]}

    def execute_sql(self, state: PipelineState) -> PipelineState:
        if not state.get("sql_approved"):
            raise RuntimeError("SQL execution blocked: explicit SQL approval is required")
        try:
            validate_readonly_sql(state["sql"])
            return {"data": database.execute(state["sql"], limit=500)}
        except Exception as error:
            return {"error": str(error), "data": []}

    def develop_report(self, state: PipelineState) -> PipelineState:
        result = json_object(self.llm.run(
            "Create a concise business report from the SQL data. Return JSON with "
            "title, summary, insights (array), chart_type, and chart_title.",
            json.dumps({
                "requirement": state["requirement"].__dict__,
                "plan": state["plan"].__dict__,
                "data": state["data"][:100],
            }),
        ))
        return {"report": result}

    def review_report(self, state: PipelineState) -> PipelineState:
        result = json_object(self.llm.run(
            "Review the report. Return JSON with approved (boolean) and "
            "review_note (string). Approve only if every visible figure and claim is grounded in the data.",
            json.dumps({
                "report": state["report"],
                "row_count": len(state["data"]),
            }),
        ))
        data = state["data"]
        verification = self._verify_report_data(state["report"], data)
        approved = bool(result.get("approved")) and verification["passed"]
        note = str(result.get("review_note", "")).strip()
        if not verification["passed"]:
            note = " ".join([note, "Independent data verification failed: " + "; ".join(verification["issues"])]).strip()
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
        if row_count > 500:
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
        append_audit({
            "event": "sql_approved",
            "request_title": result.requirement.title,
            "actor": actor,
            "sql_hash": result.sql_hash,
        })
        return self.execute_approved(result)

    def execute_approved(self, result: ReportResult) -> ReportResult:
        if not result.sql_approved:
            raise RuntimeError("SQL execution blocked: explicit SQL approval is required")
        validate_readonly_sql(result.sql)
        exact_hash = sql_hash(result.sql)
        if exact_hash != result.sql_hash:
            raise RuntimeError("SQL changed after approval; reapproval is required")
        try:
            result.data = database.execute(result.sql, limit=500)
        except Exception as error:
            append_audit({
                "event": "sql_execution_failed",
                "request_title": result.requirement.title,
                "sql_hash": exact_hash,
                "error": str(error),
            })
            raise

        append_audit({
            "event": "sql_executed",
            "request_title": result.requirement.title,
            "sql_hash": exact_hash,
            "row_count": len(result.data),
        })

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
        append_audit({
            "event": "report_reviewed",
            "request_title": result.requirement.title,
            "sql_hash": exact_hash,
            "approved": result.approved,
            "verification": result.verification,
        })
        return result

    def approve_report(self, result: ReportResult, actor: str = "requester") -> ReportResult:
        if not result.sql_approved:
            raise RuntimeError("Final approval blocked: SQL approval is required")
        if not result.approved or not result.verification.get("passed"):
            raise RuntimeError("Final approval blocked: report verification failed")
        result.final_approval_actor = actor
        append_audit({
            "event": "final_report_approved",
            "request_title": result.requirement.title,
            "actor": actor,
            "sql_hash": result.sql_hash,
            "report_title": result.report.get("title", ""),
        })
        return result
