"""Workflow state and status.

State values are plain JSON (contracts are stored as dicts and rebuilt inside
nodes), so checkpoints stay portable and safe to deserialise.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypedDict


class WorkflowState(TypedDict, total=False):
    request_id: str
    app_id: str
    title: str
    request_text: str
    requested_by: str
    source: str
    document: dict | None
    run_meta: dict

    clarifications: dict[str, str]
    clarification_rounds: int
    pending_questions: list[str]
    interpretation: dict
    requirement: dict
    interpret_evidence: list[dict]

    evidence: list[dict]
    context: dict
    context_text: str

    feedback: str
    rejection_rounds: int
    candidates: list[dict]
    alternatives: list[dict]
    validations: dict[str, dict]
    selected: dict | None
    approval_note: str
    approvals: list[dict]
    approval_ref: str

    result: dict
    masked_columns: list[str]

    report: dict                 # ReportSpec (Agent C)
    plotted: dict                # values actually drawn on the main chart
    extra_plotted: list[dict]    # values drawn on each extra chart, in order
    chart_path: str              # main chart image
    chart_paths: list[str]       # every chart image drawn (main first)
    verification: dict           # VerificationResult (Agent D)
    report_hash: str
    report_feedback: str
    fix_rounds: int
    report_rejections: int
    deliverables: list[dict]

    decision: str
    escalation: str
    status: str
    message: str
    error_code: str


STAGES = {
    "clarification": "awaiting_clarification",
    "sql_approval": "awaiting_sql_approval",
    "report_approval": "awaiting_report_approval",
    "escalation": "escalated",
}


@dataclass
class WorkflowStatus:
    request_id: str
    stage: str
    payload: dict[str, Any] | None
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def waiting(self) -> bool:
        return self.payload is not None

    @property
    def done(self) -> bool:
        return self.payload is None and self.stage in {"delivered", "refused", "cancelled", "failed"}
