"""Case log page: the timeline of any request (same data as python -m src.tools.case_report)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.config import get_config
from src.tools.case_report import CONFIDENCE_COLUMNS, list_requests, load_case, to_markdown
from src.ui.brand import page_header

config = get_config()
if (principal := st.session_state.get("principal")) is not None:
    from src.ui.access import require_page

    require_page(principal, "view_case_log", "the case log")
page_header("Case log", ":material/timeline:",
            "The full story of any request: steps, versions, evidence, SQL candidates, approvals and checks.")
requests = list_requests(config)
if not requests:
    st.info("No requests have been logged yet.", title="Nothing to show", icon=":material/timeline:")
    st.stop()

ids = [r["request_id"] for r in requests]
current = st.session_state.get("request_id")
if current in ids and st.session_state.get("case_request_id") not in ids:
    st.session_state.case_request_id = current
request_id = st.selectbox("Request", ids, key="case_request_id",
                          format_func=lambda rid: f"{rid}  (current)" if rid == current else rid,
                          help="Most recent first. PROD runs appear here too.")
case = load_case(request_id, config)
summary, versions = case.summary, case.versions

with st.container(horizontal=True):
    st.metric("Status", summary["status"], border=True)
    st.metric("Elapsed", f"{summary['elapsed_s']} s", border=True)
    st.metric("Steps", summary["steps"], border=True)
    st.metric("LLM calls", summary["llm_calls"], border=True)
    st.metric("Tokens", f"{summary['tokens']:,}", border=True)
    st.metric("Errors", summary["errors"], border=True)
if summary["request"]:
    st.markdown(f"**Request** ({summary['source'] or '-'}): {summary['request']}")

with st.container(border=True):
    st.markdown("**Versions**")
    st.caption(f"Environment {versions.get('environment', '-')} · adapter {versions.get('adapter', '-')} · "
               f"index {versions.get('index_version', '-')}")
    if versions.get("prompt_versions"):
        st.caption("Prompts: " + ", ".join(f"{k} {v}" for k, v in versions["prompt_versions"].items()))
    if versions.get("llm_profiles"):
        st.caption("Models: " + ", ".join(f"{k}: {v}" for k, v in versions["llm_profiles"].items()))

st.subheader("Steps", anchor=False)
st.dataframe(pd.DataFrame(case.steps, columns=["time", "step", "agent", "outcome", "duration_ms", "error_code", "message"]),
             hide_index=True, alt="Workflow steps with durations",
             column_config={"duration_ms": st.column_config.NumberColumn("Duration (ms)", format="%.0f")})

SECTIONS = {
    "Evidence": (case.evidence, ["step", "source_id", "score", "index_version"]),
    "SQL candidates": (case.candidates, ["candidate_id", "kind", "score", "detail"]),
    "Confidence": (case.confidence, CONFIDENCE_COLUMNS),
    "Validation": (case.validation, ["time", "event", "sql_hash", "codes", "message"]),
    "Approvals": (case.approvals, ["time", "event", "actor", "decision", "hash", "comment"]),
    "Execution": (case.executions, ["time", "event", "rows", "duration_ms", "approval_ref"]),
    "Verification": (case.verification, ["time", "event", "failed_checks", "message"]),
    "Delivery": (case.delivery, ["time", "event", "message", "files"]),
    "LLM calls": (case.llm_calls, ["step", "agent", "prompt", "model", "duration_ms", "tokens_in", "tokens_out"]),
    "Errors": (case.errors, ["time", "event", "error_code", "message"]),
}
section = st.segmented_control("Details", [f"{name} ({len(rows)})" for name, (rows, _) in SECTIONS.items()],
                               default=f"Evidence ({len(case.evidence)})", key="case_section", required=True)
name = section.rsplit(" (", 1)[0]
rows, columns = SECTIONS[name]
st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True, alt=f"{name} for this request")

st.download_button("Download case report (Markdown)", data=to_markdown(case), file_name=f"case_{request_id}.md",
                   mime="text/markdown", icon=":material/download:")
