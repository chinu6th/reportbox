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
