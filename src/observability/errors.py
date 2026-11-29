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
CFG_AGENT_UNKNOWN = register("RB-CFG-005", "Agent has no LLM profile", "Add the agent under agents: in config/llm.yaml.")

# --- LLM ---------------------------------------------------------------------
LLM_DISABLED = register("RB-LLM-001", "LLM is disabled in this environment", "Expected in prod; run LLM steps in dev or uat.")
LLM_BAD_OUTPUT = register("RB-LLM-002", "LLM output did not match the expected schema", "Check the prompt version and model; retry or escalate.")
LLM_CALL_FAILED = register("RB-LLM-003", "LLM provider call failed after retries", "Check network, API key, quota and provider status.")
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

# --- Approval ----------------------------------------------------------------
APPROVAL_MISSING = register("RB-APPROVAL-001", "Execution requested without SQL approval", "Approve the SQL before executing it.")
APPROVAL_HASH = register("RB-APPROVAL-002", "SQL changed after approval", "Review and approve the changed SQL again.")

# --- Database ----------------------------------------------------------------
DB_CONNECT = register("RB-DB-001", "Cannot connect to the database", "Check host, port, database, user and password.")
DB_TIMEOUT = register("RB-DB-002", "Query timed out or was cancelled", "Narrow the query or raise statement_timeout_ms.")
DB_QUERY = register("RB-DB-003", "Database rejected or failed the query", "Read the database message in the log entry.")
DB_MCP = register("RB-DB-004", "MCP database server unavailable or failed", "Check the MCP server log and its startup command.")
DB_PARAMS = register("RB-DB-005", "Query parameters missing or unexpected", "Pass exactly the :name parameters the SQL uses.")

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
