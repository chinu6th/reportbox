"""Agent D - verifier. Deterministic (no LLM): wraps ``src.reporting.verify`` and logs the outcome.

The checks themselves live in ``src/reporting/verify.py`` so the PROD runtime can
reuse them without importing the agents package.
"""
from __future__ import annotations

from ..contracts import ReportSpec, Requirement, VerificationResult
from ..observability import Event, log_event
from ..observability.errors import VERIFY_FAILED
from ..reporting.verify import verify_report


def verify(spec: ReportSpec, result: dict, *, plotted: dict, requirement: Requirement | None,
           context_text: str = "", tolerance: float = 0.005, extra_plotted: list[dict] | None = None) -> VerificationResult:
    outcome = verify_report(spec, result["rows"], result["columns"], truncated=result.get("truncated", False),
                            plotted=plotted, extra_plotted=extra_plotted, requirement=requirement,
                            context_text=context_text, tolerance=tolerance)
    failed = [c.name for c in outcome.checks if not c.passed]
    if outcome.passed:
        log_event(Event.VERIFIER_PASSED, f"{len(outcome.checks)} checks passed", checks=len(outcome.checks))
    else:
        log_event(Event.VERIFIER_FAILED, "; ".join(outcome.issues)[:300], outcome="warn", error_code=VERIFY_FAILED,
                  failed_checks=failed)
    return outcome
