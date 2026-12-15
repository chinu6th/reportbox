"""Shared resources and helpers for the DEV/UAT studio (src/ui/app.py and its pages)."""
from __future__ import annotations

import re

from typing import Any, Callable

import streamlit as st
from pydantic import ValidationError

from src.config import get_config, set_active_app
from src.workflow import ReportWorkflow

STAGE_LABELS = {
    "awaiting_clarification": ("Needs your answer", "orange"),
    "awaiting_sql_approval": ("SQL review", "blue"),
    "awaiting_report_approval": ("Report review", "violet"),
    "escalated": ("Escalated", "orange"),
    "delivered": ("Delivered", "green"),
    "refused": ("Refused", "red"),
    "cancelled": ("Cancelled", "gray"),
    "failed": ("Failed", "red"),
}


# Builds the workflow; tests replace it to inject a scripted LLM and an in-memory database.
WORKFLOW_FACTORY: Callable[[], ReportWorkflow] = lambda: ReportWorkflow(config=get_config())  # noqa: E731


@st.cache_resource
def get_workflow(app_id: str) -> ReportWorkflow:
    """One workflow per application and server process. Its checkpointer holds every open request,
    so a request survives reruns and page switches (not a server restart)."""
    return WORKFLOW_FACTORY()


def switch_application(app_id: str) -> None:
    """Process-wide: drops the gateway, MCP server, retriever, prompts and open requests of the old app."""
    from src.db import set_gateway
    from src.db.mcp_client import reset_mcp_client
    from src.llm.prompts import reset_prompt_registry
    from src.rag.retriever import reset_retriever

    set_active_app(app_id)
    set_gateway(None)
    reset_mcp_client()
    reset_retriever()
    reset_prompt_registry()
    get_workflow.clear()


def actor() -> str:
    """Who is acting: the signed-in email, or the typed name when sign-in is off."""
    principal = st.session_state.get("principal")
    if principal is not None:
        return principal.id
    return (st.session_state.get("reviewer") or "").strip() or "studio-user"


def stage_badge(stage: str) -> None:
    label, color = STAGE_LABELS.get(stage, (stage, "gray"))
    st.badge(label, color=color)


def records(items: list[dict], columns: list[str]) -> list[dict[str, Any]]:
    return [{c: item.get(c) for c in columns} for item in items]


def to_report_id(text: str) -> str:
    """Any wording -> a valid report id: lower case letters, digits and _, starting with a letter."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:60].rstrip("_")
    return slug if slug[:1].isalpha() else f"report_{slug}".rstrip("_")


def validation_message(error: ValidationError) -> str:
    """'report_id: String should match pattern ...' instead of '1 validation error for ReportDefinition'."""
    return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'value'}: {e['msg']}" for e in error.errors())
