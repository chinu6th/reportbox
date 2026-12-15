"""Error-code registry (P5).

Every failure that reaches a user or a log carries a stable code such as
``RB-CFG-001``. Codes are registered here once; ``docs/error_codes.md`` must
list every registered code (enforced by a unit test).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ErrorCode:
    code: str
    title: str
    action: str


_REGISTRY: dict[str, ErrorCode] = {}


def register(code: str, title: str, action: str) -> str:
    if code in _REGISTRY:
        raise ValueError(f"Duplicate error code {code}")
    _REGISTRY[code] = ErrorCode(code, title, action)
    return code


def get_error(code: str) -> ErrorCode:
    return _REGISTRY[code]


def all_codes() -> list[ErrorCode]:
    return sorted(_REGISTRY.values(), key=lambda item: item.code)


# --- Configuration -----------------------------------------------------------
CFG_INVALID = register("RB-CFG-001", "Configuration is invalid", "Fix the file and key named in the message, then restart.")
CFG_SECRET_MISSING = register("RB-CFG-002", "Required secret is not set", "Add the named variable to .env and restart.")
CFG_ADAPTER_UNAVAILABLE = register("RB-CFG-003", "Database adapter is not available", "Use an adapter listed in docs/adapter_matrix.md.")
CFG_APP_NOT_FOUND = register("RB-CFG-004", "Application profile not found", "Create config/apps/<app>.yaml or fix active_app.")
CFG_APP_NOT_SET = register("RB-CFG-006", "No application is set up yet", "Create or choose one on the studio Setup page, or run python -m src.tools.new_app.")
CFG_AGENT_UNKNOWN = register("RB-CFG-005", "Agent has no LLM profile", "Add the agent under agents: in config/llm.yaml.")

# --- LLM ---------------------------------------------------------------------
LLM_DISABLED = register("RB-LLM-001", "LLM is disabled in this environment", "Expected in prod; run LLM steps in dev or uat.")
LLM_BAD_OUTPUT = register("RB-LLM-002", "LLM output did not match the expected schema", "Check the prompt version and model; retry or escalate.")
LLM_CALL_FAILED = register("RB-LLM-003", "LLM provider call failed after retries", "Check network, API key, quota and provider status.")
LLM_TIME_BUDGET = register("RB-LLM-005", "LLM work exceeded its time budget", "The provider is slow or unreachable; try again later or raise tot.max_seconds.")
LLM_PROVIDER_UNSUPPORTED = register("RB-LLM-004", "LLM provider is unknown or not installed", "Install the provider package or fix llm.yaml.")

# --- Prompts -----------------------------------------------------------------
PROMPT_NOT_FOUND = register("RB-PROMPT-001", "Prompt template not found", "Add the prompt file or fix the prompt id.")
PROMPT_VARIABLE_MISSING = register("RB-PROMPT-002", "Prompt variable missing", "Pass every variable the prompt declares.")
PROMPT_INVALID = register("RB-PROMPT-003", "Prompt file is invalid", "Fix the prompt file named in the message.")

# --- SQL validation ----------------------------------------------------------
SQL_PARSE = register("RB-SQL-001", "SQL is empty or cannot be parsed", "Regenerate or correct the SQL.")
SQL_MULTIPLE = register("RB-SQL-002", "More than one SQL statement", "Submit exactly one SELECT statement.")
SQL_NOT_SELECT = register("RB-SQL-003", "Statement is not a read-only query", "Only SELECT or WITH ... SELECT is allowed.")
SQL_FORBIDDEN = register("RB-SQL-004", "Forbidden SQL construct", "Remove the write, DDL, INTO, locking or session clause.")
SQL_FUNCTION = register("RB-SQL-005", "Forbidden database function", "Remove the function named in the message.")
SQL_TABLE = register("RB-SQL-006", "Table is unknown or not allowed", "Use only tables of the allowlisted schemas.")
SQL_COLUMN = register("RB-SQL-007", "Column is unknown or ambiguous", "Use existing columns and qualify ambiguous ones.")
SQL_POLICY = register("RB-SQL-008", "Column is blocked by the data policy", "Remove the column or request a policy change.")
SQL_MAPPING = register("RB-SQL-010", "SQL does not use the columns chosen for the request", "Use the mapped columns, not a similar measure copied from a sample query, or choose another mapping.")
SQL_PERIOD = register("RB-SQL-011", "SQL ignores the period the request asked for", "Filter on the requested year or date.")
SQL_BALANCE = register("RB-SQL-009", "Balance aggregated across dates or row by row", "Total the balance per snapshot date first.")

# --- Approval ----------------------------------------------------------------
APPROVAL_MISSING = register("RB-APPROVAL-001", "Execution requested without SQL approval", "Approve the SQL before executing it.")
APPROVAL_HASH = register("RB-APPROVAL-002", "SQL changed after approval", "Review and approve the changed SQL again.")
APPROVAL_REPORT = register("RB-APPROVAL-003", "Report not approved, or changed after approval", "Review and approve the current report before delivery.")

# --- Verification and delivery -----------------------------------------------------
VERIFY_FAILED = register("RB-VERIFY-001", "Report does not match the data", "Read the failed checks; the visualizer retries, then the request escalates.")
VERIFY_BLOCKED = register("RB-VERIFY-002", "Delivery blocked: report not verified", "Only reports that passed verification can be delivered.")
FREEZE_NOT_ELIGIBLE = register("RB-FREEZE-001", "Report cannot be frozen", "Freeze only delivered reports whose SQL and report approvals and verification are intact.")
FREEZE_PARAMETER = register("RB-FREEZE-002", "Parameter value not found once in the approved SQL", "Pick a literal that appears exactly once, or leave it fixed.")
FREEZE_NOT_EQUIVALENT = register("RB-FREEZE-003", "Parameterized SQL does not reproduce the approved data", "Check the parameter defaults; the data may also have changed since approval.")
PROD_NOT_FOUND = register("RB-PROD-001", "Frozen report or version not found", "List the catalog: python -m src.runtime.prod_runner list")
PROD_TAMPERED = register("RB-PROD-002", "Frozen definition was modified after freezing", "Restore the file or freeze a new version; definitions are never edited.")
PROD_ENVIRONMENT = register("RB-PROD-003", "Definition does not match this environment", "Run it where the same application, adapter and dialect are configured.")
PROD_PARAMETER = register("RB-PROD-004", "Report parameter is invalid", "Pass every required parameter with the declared type and range.")
DELIVERY_FAILED = register("RB-DELIVERY-001", "Report export failed", "Check the exports directory and the exception in the request log.")

# --- Database ----------------------------------------------------------------
DB_CONNECT = register("RB-DB-001", "Cannot connect to the database", "Check host, port, database, user and password.")
DB_TIMEOUT = register("RB-DB-002", "Query timed out or was cancelled", "Narrow the query or raise statement_timeout_ms.")
DB_QUERY = register("RB-DB-003", "Database rejected or failed the query", "Read the database message in the log entry.")
DB_MCP = register("RB-DB-004", "MCP database server unavailable or failed", "Check the MCP server log and its startup command.")
DB_PARAMS = register("RB-DB-005", "Query parameters missing or unexpected", "Pass exactly the :name parameters the SQL uses.")

# --- Intake ------------------------------------------------------------------
INTAKE_TYPE = register("RB-INTAKE-001", "File type not supported", "Upload a .docx, .pdf, .txt or .md file.")
INTAKE_SIZE = register("RB-INTAKE-002", "File is too large", "Upload a smaller file or raise intake.max_file_mb.")
INTAKE_EMPTY = register("RB-INTAKE-003", "File is empty", "Upload a file with content.")
INTAKE_MISMATCH = register("RB-INTAKE-004", "File content does not match its extension", "Save the file in the format its name says.")
INTAKE_MACRO = register("RB-INTAKE-005", "Macro-enabled document rejected", "Save the document without macros.")
INTAKE_ENCRYPTED = register("RB-INTAKE-006", "File is encrypted or password protected", "Remove the password and upload again.")
INTAKE_NO_TEXT = register("RB-INTAKE-007", "No extractable text (scanned document?)", "Upload a text-searchable PDF or a DOCX.")
INTAKE_CORRUPT = register("RB-INTAKE-008", "File is corrupted or unreadable", "Re-save or re-export the file.")

# --- Retrieval (RAG) -----------------------------------------------------------
RAG_NO_INDEX = register("RB-RAG-001", "No active knowledge index", "Build it offline: python -m src.rag.build_index")
RAG_MODEL_MISMATCH = register("RB-RAG-002", "Index embedding model differs from config", "Rebuild the index or restore the embedding config.")
RAG_BUILD = register("RB-RAG-003", "Index build failed", "Fix the knowledge source named in the message.")
RAG_SMOKE = register("RB-RAG-004", "Index smoke test failed; version not activated", "Improve the knowledge sources or the smoke queries.")
RAG_VERSION = register("RB-RAG-005", "Index version not found", "List versions with --list and pick an existing one.")
RAG_WEAK = register("RB-RAG-006", "Evidence too weak or conflicting to ground the request", "Clarify the request or extend the knowledge base.")

# --- Access ------------------------------------------------------------------
AUTH_NO_ACCESS = register("RB-AUTH-001", "Signed-in account has no access", "Ask an administrator to add your email or domain to the users file.")
AUTH_FORBIDDEN = register("RB-AUTH-002", "Your role does not allow this action", "Ask a user with the required role, or an administrator to change your role.")
AUTH_OWN_REQUEST = register("RB-AUTH-003", "You cannot approve a request you started", "Ask another approver; separation of duties is on (settings auth.separate_duties).")

# --- System ------------------------------------------------------------------
SYS_UNEXPECTED = register("RB-SYS-001", "Unexpected internal error", "See the exception in the request log; report a defect.")


class ReportBoxError(Exception):
    """Base error carrying a registered code and optional context fields."""

    def __init__(self, code: str, message: str, **context: Any) -> None:
        if code not in _REGISTRY:
            raise ValueError(f"Unregistered error code {code}")
        self.code = code
        self.message = message
        self.context = context
        super().__init__(f"[{code}] {message}")

    @property
    def info(self) -> ErrorCode:
        return _REGISTRY[self.code]


class ConfigError(ReportBoxError):
    def __init__(self, message: str, code: str = CFG_INVALID, **context: Any) -> None:
        super().__init__(code, message, **context)
