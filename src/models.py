from dataclasses import dataclass, field
from typing import Any

from .contracts import sha256_text


@dataclass
class BusinessRequirement:
    title: str
    description: str
    source: str = "prompt"


@dataclass
class ExecutionPlan:
    objective: str
    dimensions: list[str] = field(default_factory=list)
    measures: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    chart_type: str = "table"


@dataclass
class ReportResult:
    requirement: BusinessRequirement
    plan: ExecutionPlan
    sql: str = ""
    data: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)
    approved: bool = False
    review_note: str = ""
    artifacts: dict[str, str] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    sql_approved: bool = False
    sql_approval_actor: str = ""
    sql_hash: str = ""
    verification: dict[str, Any] = field(default_factory=dict)
    context: str = ""
    final_approval_actor: str = ""
    sql_approval_ref: str = ""
    validation: dict[str, Any] = field(default_factory=dict)
    execution_id: str = ""
    truncated: bool = False

    def __post_init__(self) -> None:
        if self.sql and not self.sql_hash:
            self.sql_hash = sha256_text(self.sql)
