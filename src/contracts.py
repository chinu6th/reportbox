"""Typed messages exchanged between ReportBox components (planner §7).

Agents return these models, never free text. Unknown fields are rejected.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- intake
class IntakeDocument(Contract):
    filename: str
    extension: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    sha256: str
    text: str
    char_count: int = Field(ge=0)
    truncated: bool = False
    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- Agent A
class Filter(Contract):
    field: str
    operator: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not in", "between", "like"]
    value: Any


class TimeScope(Contract):
    description: str
    start: date | None = None
    end: date | None = None
    grain: Literal["day", "month", "quarter", "year"] | None = None


class SortSpec(Contract):
    by: str
    direction: Literal["asc", "desc"] = "desc"


class Requirement(Contract):
    request_id: str
    app_id: str
    title: str
    intent: str
    measures: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    filters: list[Filter] = Field(default_factory=list)
    time_scope: TimeScope | None = None
    sort: list[SortSpec] = Field(default_factory=list)
    limit: int | None = Field(None, gt=0)
    output: Literal["table", "bar", "line", "pie", "kpi"] | None = None
    ambiguities: list[str] = Field(default_factory=list)
    clarifications: dict[str, str] = Field(default_factory=dict)
    source: Literal["prompt", "document"] = "prompt"
    is_write_request: bool = False
    undefined_terms: list[str] = Field(default_factory=list)
    refusal_reason: str = ""


# --------------------------------------------------------------------------- retrieval / context
class Evidence(Contract):
    source_id: str
    doc_type: str
    table: str | None = None
    column: str | None = None
    index_version: str
    text: str
    score: float


class SchemaColumn(Contract):
    name: str
    data_type: str
    nullable: bool = True


class SchemaTable(Contract):
    schema_name: str
    name: str
    columns: list[SchemaColumn]
    primary_key: list[str] = Field(default_factory=list)


class ForeignKey(Contract):
    table: str
    column: str
    ref_table: str
    ref_column: str
    schema_name: str = ""
    ref_schema: str = ""


class SQLContext(Contract):
    requirement: Requirement
    evidence: list[Evidence]
    tables: list[SchemaTable]
    foreign_keys: list[ForeignKey] = Field(default_factory=list)
    dialect: str
    policy_version: str
    conflicts: list[str] = Field(default_factory=list)
    token_budget_used: int = Field(0, ge=0)
    truncated: bool = False


# --------------------------------------------------------------------------- Agent B / validation
class SchemaMapping(Contract):
    mapping_id: str
    terms: dict[str, str]
    rationale: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class SQLCandidate(Contract):
    candidate_id: str
    mapping_id: str | None = None
    sql: str
    dialect: str
    sql_hash: str = ""
    hard_checks: dict[str, bool] = Field(default_factory=dict)
    soft_scores: dict[str, float] = Field(default_factory=dict)
    total_score: float = 0.0
    pruned: bool = False
    prune_reason: str = ""
    rationale: str = ""
    assumptions: list[str] = Field(default_factory=list)
    stage: str = ""

    @model_validator(mode="after")
    def _hash(self) -> "SQLCandidate":
        expected = sha256_text(self.sql)
        if self.sql_hash and self.sql_hash != expected:
            raise ValueError("sql_hash does not match sql")
        self.sql_hash = expected
        return self


class ValidationResult(Contract):
    passed: bool
    reason_codes: list[str] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    pii_columns: list[str] = Field(default_factory=list)
    pii_output_columns: list[str] = Field(default_factory=list)  # result columns derived from PII columns
    parameters: list[str] = Field(default_factory=list)
    sql_hash: str
    dialect: str
    policy_version: str
    catalog_hash: str = ""


class Approval(Contract):
    kind: Literal["sql", "report"]
    actor: str
    decision: Literal["approve", "reject", "edit", "choose"]
    comment: str = ""
    artifact_hash: str
    timestamp: datetime = Field(default_factory=_utcnow)


# --------------------------------------------------------------------------- execution
class QueryResult(Contract):
    execution_id: str
    adapter: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int = Field(ge=0)
    truncated: bool = False
    duration_ms: float = Field(ge=0)
    sql_hash: str


# --------------------------------------------------------------------------- Agents C and D
class Insight(Contract):
    text: str
    claimed_values: list[float | int | str] = Field(default_factory=list)


class ChartSpec(Contract):
    type: Literal["bar", "grouped_bar", "line", "pie", "table", "kpi"]
    x: str | None = None
    y: list[str] = Field(default_factory=list)
    series: str | None = None
    aggregation: Literal["none", "sum", "avg", "count", "min", "max"] = "none"
    title: str = ""


class ReportSpec(Contract):
    title: str
    summary: str
    insights: list[Insight] = Field(default_factory=list)
    chart: ChartSpec
    table_columns: list[str] = Field(default_factory=list)


class VerificationCheck(Contract):
    name: str
    passed: bool
    expected: Any = None
    actual: Any = None
    detail: str = ""


class VerificationResult(Contract):
    passed: bool
    checks: list[VerificationCheck] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


def report_hash(spec: dict, sql_hash: str, rows: list[dict]) -> str:
    """Fingerprint of what a reviewer approves: the report spec, the SQL and the exact data."""
    import json

    payload = json.dumps({"spec": spec, "sql_hash": sql_hash, "rows": rows}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- freeze / PROD
class ParameterSpec(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    type: Literal["string", "integer", "number", "date", "boolean"]
    required: bool = True
    allowed_values: list[Any] | None = None
    minimum: float | None = None
    maximum: float | None = None
    default: Any = None


class ReportDefinition(Contract):
    """A frozen, approved report. PROD runs only these; they are never edited (new version instead)."""

    app_id: str
    report_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    title: str
    description: str = ""
    adapter: str
    dialect: str
    sql: str
    sql_hash: str
    parameters: list[ParameterSpec] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    masked_columns: list[str] = Field(default_factory=list)
    chart: ChartSpec
    table_columns: list[str] = Field(default_factory=list)
    narrative_template: str = ""
    limit: int | None = None
    sort: list[SortSpec] = Field(default_factory=list)
    approvals: list[Approval] = Field(default_factory=list)
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    model_versions: dict[str, str] = Field(default_factory=dict)
    index_version: str | None = None
    catalog_hash: str | None = None
    policy_version: str = ""
    source_request_id: str = ""
    approved_sql_hash: str = ""        # the SQL as approved, before literals became parameters
    report_hash: str = ""              # the report approval this definition comes from
    data_fingerprint: str = ""         # rows of the default-parameter run at freeze time
    frozen_by: str = ""
    created_at: datetime = Field(default_factory=_utcnow)

    @model_validator(mode="after")
    def _hash(self) -> "ReportDefinition":
        if self.sql_hash != sha256_text(self.sql):
            raise ValueError("sql_hash does not match sql")
        return self


class RunMetadata(Contract):
    request_id: str
    app_id: str
    environment: Literal["dev", "uat", "prod"]
    adapter: str
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    llm_profiles: dict[str, str] = Field(default_factory=dict)
    index_version: str | None = None


# --------------------------------------------------------------------------- LLM output schemas
# What the agents ask the model to return. Kept free of `Any` and open dicts so
# they also work with providers that enforce strict JSON schemas.
class InterpretedFilter(Contract):
    field: str
    operator: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not in", "between", "like"]
    value: str


class InterpretedRequest(Contract):
    """Agent A output: the request in business terms, plus what is unclear or not allowed."""

    title: str
    intent: str
    measures: list[str]
    dimensions: list[str]
    filters: list[InterpretedFilter]
    time_scope: str
    sort: list[SortSpec]
    limit: int | None
    output: Literal["table", "bar", "line", "pie", "kpi"] | None
    ambiguities: list[str]
    undefined_terms: list[str]
    is_write_request: bool
    refusal_reason: str


class TermTarget(Contract):
    term: str
    target: str


class MappingProposal(Contract):
    terms: list[TermTarget]
    rationale: str


class MappingProposals(Contract):
    """ToT stage 1: alternative business-term -> schema mappings."""

    mappings: list[MappingProposal]


class SQLDraft(Contract):
    sql: str
    rationale: str
    assumptions: list[str]


class SQLDrafts(Contract):
    """ToT stage 2: alternative SQL drafts for one mapping."""

    drafts: list[SQLDraft]


class JudgeScore(Contract):
    candidate_id: str
    semantic: float = Field(ge=0, le=1)
    reason: str


class JudgeScores(Contract):
    """ToT soft scoring: semantic fit of each candidate to the requirement."""

    scores: list[JudgeScore]


class InsightDraft(Contract):
    text: str
    claimed_values: list[float]


class ChartDraft(Contract):
    type: Literal["bar", "grouped_bar", "line", "pie", "table", "kpi"]
    x: str
    y: list[str]
    series: str
    aggregation: Literal["none", "sum", "avg", "count", "min", "max"]
    title: str


class VisualizerOutput(Contract):
    """Agent C output: chart choice and narrative. Every number in the text goes into claimed_values."""

    title: str
    summary: str
    insights: list[InsightDraft]
    chart: ChartDraft
    table_columns: list[str]

    def to_spec(self) -> ReportSpec:
        chart = self.chart
        return ReportSpec(
            title=self.title, summary=self.summary,
            insights=[Insight(text=i.text, claimed_values=list(i.claimed_values)) for i in self.insights],
            chart=ChartSpec(type=chart.type, x=chart.x or None, y=list(chart.y), series=chart.series or None,
                            aggregation=chart.aggregation, title=chart.title),
            table_columns=list(self.table_columns),
        )
