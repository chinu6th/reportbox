"""Fixed catalogue of log and audit event names (P5).

Logging an event that is not in this catalogue raises ``ValueError``, so event
names stay consistent and every case can be analysed with the same queries.
"""
from enum import Enum


class Event(str, Enum):
    # Lifecycle
    CONFIG_LOADED = "config.loaded"
    APP_DELETED = "app.deleted"
    AUTH_DENIED = "auth.denied"
    PROMPTS_LOADED = "prompts.loaded"
    REQUEST_RECEIVED = "request.received"
    REQUEST_CLOSED = "request.closed"

    # Generic step wrapper (field `step` names the step)
    STEP_STARTED = "step.started"
    STEP_COMPLETED = "step.completed"
    STEP_FAILED = "step.failed"

    # Intake
    INTAKE_VALIDATED = "intake.validated"
    INTAKE_EXTRACTED = "intake.extracted"
    INTAKE_REJECTED = "intake.rejected"

    # Agent A
    INTERPRETER_COMPLETED = "interpreter.completed"
    INTERPRETER_CLARIFICATION_REQUESTED = "interpreter.clarification_requested"

    # Retrieval
    RAG_INDEX_BUILT = "rag.index_built"
    RAG_INDEX_ACTIVATED = "rag.index_activated"
    RAG_INDEX_LOADED = "rag.index_loaded"
    RAG_RETRIEVED = "rag.retrieved"
    CONTEXT_BUILT = "context.built"

    # Agent B / Tree-of-Thought
    TOT_MAPPING_GENERATED = "tot.mapping_generated"
    TOT_CANDIDATE_SCORED = "tot.candidate_scored"
    TOT_CANDIDATE_PRUNED = "tot.candidate_pruned"
    TOT_ESCALATED = "tot.escalated"
    SQL_CANDIDATES_GENERATED = "sql.candidates_generated"
    SQL_CANDIDATES_REJECTED = "sql.candidates_rejected"
    SQL_VALIDATED = "sql.validated"
    SQL_REJECTED = "sql.rejected"
    SQL_CONFIDENCE = "sql.confidence"

    # Human approvals
    APPROVAL_SQL_GRANTED = "approval.sql.granted"
    APPROVAL_SQL_REJECTED = "approval.sql.rejected"
    APPROVAL_REPORT_GRANTED = "approval.report.granted"
    APPROVAL_REPORT_REJECTED = "approval.report.rejected"

    # Database
    DB_EXPLAINED = "db.explained"
    DB_EXECUTED = "db.executed"
    DB_FAILED = "db.failed"

    # Agents C and D
    VISUALIZER_COMPLETED = "visualizer.completed"
    VERIFIER_PASSED = "verifier.passed"
    VERIFIER_FAILED = "verifier.failed"

    # Delivery and release
    DELIVERY_EXPORTED = "delivery.exported"
    REPORT_FROZEN = "report.frozen"
    REPORT_ACTIVATED = "report.activated"
    PROD_RUN_STARTED = "prod.run.started"
    PROD_RUN_FAILED = "prod.run.failed"
    PROD_RUN_COMPLETED = "prod.run.completed"

    # LLM calls
    LLM_CALL_COMPLETED = "llm.call.completed"
    LLM_CALL_RETRY = "llm.call.retry"
    LLM_CALL_FAILED = "llm.call.failed"
