from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any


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

    def __post_init__(self) -> None:
        if self.sql:
            self.sql_hash = sha256(self.sql.encode("utf-8")).hexdigest()
