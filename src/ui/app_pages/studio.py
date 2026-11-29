"""Studio page: drive one request through the authoring workflow, pause by pause."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from src.config import get_config
from src.observability import ReportBoxError
from src.ui.support import actor, get_workflow, records, stage_badge

config = get_config()
workflow = get_workflow(config.app.app_id)
MIME = {"pdf": "application/pdf", "csv": "text/csv",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def advance(label: str, call, *args, **kwargs) -> None:
    """Run a workflow call (LLM and database work: seconds to a minute) and rerun the page."""
    try:
        with st.spinner(label):
            status = call(*args, **kwargs)
    except ReportBoxError as error:
        st.error(error.message, title=f"{error.code}", icon=":material/error:")
        return
    st.session_state.request_id = status.request_id
    st.rerun()


def new_request() -> None:
    st.session_state.request_id = None
    for key in ("intake_doc", "freeze_result"):
        st.session_state.pop(key, None)


# --------------------------------------------------------------------------- new request
def render_new_request() -> None:
    st.subheader("New report request", anchor=False)
    source = st.segmented_control("Start from", ["Prompt", "BRD document"], default="Prompt", key="source",
                                  required=True)
    if source == "Prompt":
        with st.form("prompt_form", border=False):
            title = st.text_input("Title (optional)", key="req_title")
            text = st.text_area("What do you need?", key="req_text", height=120,
                                placeholder="e.g. Top 10 customers by AUM at the end of 2024 with AUM above 10 million")
            go = st.form_submit_button("Start", type="primary", icon=":material/play_arrow:")
        if go:
            if not text.strip():
                st.warning("Describe the report first.", icon=":material/edit:")
            else:
                advance("Interpreting the request and generating SQL…", workflow.start, text.strip(),
                        title=title.strip() or None)
        return

    allowed = [e.lstrip(".") for e in config.settings.intake.allowed_extensions]
    upload = st.file_uploader("Business requirement document", type=allowed, key="brd_upload",
                              max_upload_size=config.settings.intake.max_file_mb)
    if upload is None:
        st.caption(f"Accepted: {', '.join(allowed)} up to {config.settings.intake.max_file_mb} MB. "
                   "The document is used to understand the request only; it never enters the knowledge index.")
        return
    from src.intake import extract_document

    try:
        document = extract_document(upload.name, upload.getvalue(), config)
    except ReportBoxError as error:
        st.error(error.message, title=f"Document rejected ({error.code})", icon=":material/gpp_bad:")
        return
    for warning in document.warnings:
        st.warning(warning, icon=":material/warning:")
    st.caption(f"{document.filename} · {document.char_count:,} characters"
               + (" (truncated)" if document.truncated else "") + f" · sha256 {document.sha256[:12]}")
    with st.form("brd_form", border=False):
        text = st.text_area("Extracted requirement (check and edit before starting)", value=document.text,
                            height=260, key=f"brd_text_{document.sha256[:12]}")
        go = st.form_submit_button("Confirm and start", type="primary", icon=":material/play_arrow:")
    if go:
        meta = document.model_dump(exclude={"text"})
        advance("Interpreting the document and generating SQL…", workflow.start, text.strip(),
                title=Path(document.filename).stem, source="document", document=meta)


# --------------------------------------------------------------------------- pauses
def render_clarification(status) -> None:
    st.info("The request is ambiguous. Answer the questions so no meaning is guessed.",
            title="Clarification needed", icon=":material/help:")
    questions = status.payload.get("questions", [])
    with st.form("clarify_form", border=False):
        answers = {q: st.text_input(q, key=f"clar_{i}_{status.payload.get('round', 1)}") for i, q in enumerate(questions)}
        go = st.form_submit_button("Send answers", type="primary", icon=":material/send:")
    if go:
        if not all(a.strip() for a in answers.values()):
            st.warning("Answer every question.", icon=":material/edit:")
        else:
            advance("Re-interpreting with your answers…", workflow.resume, status.request_id,
                    {q: a.strip() for q, a in answers.items()})


def render_escalation(status) -> None:
    st.warning(status.payload.get("reason", ""), title="Needs a different request", icon=":material/report:")
    with st.form("escalation_form", border=False):
        text = st.text_area("Rephrase the request", value=status.state.get("request_text", ""), key="rephrase")
        with st.container(horizontal=True):
            again = st.form_submit_button("Try again", type="primary", icon=":material/refresh:")
            cancel = st.form_submit_button("Close request", icon=":material/close:")
    if again and text.strip():
        advance("Starting over with the new wording…", workflow.resume, status.request_id,
                {"action": "rephrase", "text": text.strip()})
    elif cancel:
        advance("Closing…", workflow.resume, status.request_id, {"action": "cancel"})


def render_requirement(requirement: dict) -> None:
    with st.container(border=True):
        st.markdown(f"**{requirement.get('title', '')}**  \n{requirement.get('intent', '')}")
        parts = {
            "Measures": ", ".join(requirement.get("measures") or []) or "-",
            "Dimensions": ", ".join(requirement.get("dimensions") or []) or "-",
            "Filters": ", ".join(f"{f['field']} {f['operator']} {f['value']}" for f in requirement.get("filters") or []) or "-",
            "Period": (requirement.get("time_scope") or {}).get("description") or "-",
            "Limit": requirement.get("limit") or "-",
        }
        st.caption(" · ".join(f"{k}: {v}" for k, v in parts.items()))


def render_evidence(state: dict) -> None:
    evidence = state.get("evidence") or []
    with st.expander(f"Evidence from the knowledge base ({len(evidence)})", icon=":material/menu_book:"):
        for item in evidence:
            st.markdown(f"**{item['source_id']}** · {item['doc_type']} · score {item['score']} · "
                        f"index {item.get('index_version', '-')}")
            st.text(item["text"][:1200])
        conflicts = (state.get("context") or {}).get("conflicts") or []
        for conflict in conflicts:
            st.warning(conflict, icon=":material/warning:")


def render_sql_review(status) -> None:
    payload, state = status.payload, status.state
    render_requirement(payload.get("requirement") or state.get("requirement") or {})
    render_evidence(state)
    if payload.get("note"):
        st.warning(payload["note"], icon=":material/info:")
    st.subheader("Proposed SQL", anchor=False)
    st.code(payload["sql"], language="sql", wrap_lines=True)
    soft = payload.get("soft_scores") or {}
    with st.container(horizontal=True):
        st.metric("Score", f"{payload.get('score') or 0:.2f}", border=True)
        for name in ("semantic", "evidence", "simplicity"):
            st.metric(name.capitalize(), f"{soft.get(name, 0):.2f}", border=True)
    st.caption(f"Tables: {', '.join(payload.get('tables') or [])} · SQL hash {payload['sql_hash'][:12]}")
    if payload.get("pii_output_columns"):
        st.info(f"Result columns {payload['pii_output_columns']} come from personal data and will be masked "
                f"({payload.get('pii_masking')}) before the report is built.", icon=":material/shield_person:")
    for assumption in payload.get("assumptions") or []:
        st.caption(f"Assumption: {assumption}")

    candidates = state.get("candidates") or []
    with st.expander(f"Tree-of-Thought candidates ({len(candidates)})", icon=":material/account_tree:"):
        st.dataframe(pd.DataFrame(records(candidates, ["candidate_id", "stage", "total_score", "pruned", "prune_reason"])),
                     hide_index=True, alt="SQL candidates with scores and prune reasons")
        for alt in payload.get("alternatives") or []:
            st.markdown(f"**Alternative {alt['candidate_id']}** · score {alt['score']}")
            st.code(alt["sql"], language="sql", wrap_lines=True)

    st.subheader("Your decision", anchor=False)
    options = ["Approve", "Choose alternative", "Edit", "Reject", "Cancel"]
    if not payload.get("alternatives"):
        options.remove("Choose alternative")
    decision = st.segmented_control("Decision", options, default="Approve", key=f"sql_decision_{payload['sql_hash'][:8]}",
                                    required=True, label_visibility="collapsed")
    with st.form("sql_form", border=False):
        response: dict = {"actor": actor()}
        if decision == "Approve":
            st.caption("The SQL runs read-only through the MCP server; the server checks this exact hash.")
            response["decision"] = "approve"
        elif decision == "Choose alternative":
            response["decision"] = "choose"
            response["candidate_id"] = st.selectbox("Alternative", [a["candidate_id"] for a in payload["alternatives"]])
        elif decision == "Edit":
            response["decision"] = "edit"
            response["sql"] = st.text_area("Edited SQL (validated again; needs a new approval)", value=payload["sql"],
                                           height=220)
        elif decision == "Reject":
            response["decision"] = "reject"
            response["comment"] = st.text_area("What is wrong? (sent to the SQL generator)")
        else:
            response["decision"] = "cancel"
        response.setdefault("comment", "")
        go = st.form_submit_button(decision, type="primary")
    if go:
        if decision == "Reject" and not response["comment"].strip():
            st.warning("Say what is wrong so the next attempt can fix it.", icon=":material/edit:")
        else:
            advance("Working…", workflow.resume, status.request_id, response)


def render_report_review(status) -> None:
    payload = status.payload
    report, verification = payload["report"], payload["verification"]
    if payload.get("note"):
        st.warning(payload["note"], icon=":material/info:")
    st.subheader(report["title"], anchor=False)
    st.markdown(report["summary"])
    for insight in report.get("insights") or []:
        st.markdown(f"- {insight['text']}")
    if payload.get("chart_path") and Path(payload["chart_path"]).exists():
        st.image(payload["chart_path"], alt=report["chart"].get("title") or "Report chart", width="stretch")
    checks = verification["checks"]
    passed = sum(1 for c in checks if c["passed"])
    with st.expander(f"Verification: {passed} of {len(checks)} checks passed", icon=":material/verified:",
                     expanded=passed != len(checks)):
        st.dataframe(pd.DataFrame([{"check": c["name"], "passed": c["passed"], "detail": c["detail"]} for c in checks]),
                     hide_index=True, alt="Deterministic verification checks")
    st.caption(f"{payload['row_count']} rows · preview of the first {len(payload['preview_rows'])}"
               + (f" · masked: {', '.join(payload['masked_columns'])}" if payload.get("masked_columns") else ""))
    st.dataframe(pd.DataFrame(payload["preview_rows"], columns=payload["columns"]), hide_index=True,
                 alt="Result preview")
    with st.expander("SQL", icon=":material/code:"):
        st.code(payload["sql"], language="sql", wrap_lines=True)

    st.subheader("Your decision", anchor=False)
    decision = st.segmented_control("Decision", ["Approve", "Revise the report", "The data is wrong", "Cancel"],
                                    default="Approve", key=f"report_decision_{payload['report_hash'][:8]}",
                                    required=True, label_visibility="collapsed")
    with st.form("report_form", border=False):
        comment = ""
        if decision in ("Revise the report", "The data is wrong"):
            comment = st.text_area("What should change?")
        go = st.form_submit_button(decision, type="primary")
    if go:
        if decision == "Approve":
            response = {"decision": "approve", "actor": actor()}
        elif decision == "Cancel":
            response = {"decision": "cancel", "actor": actor()}
        elif not comment.strip():
            st.warning("Say what should change.", icon=":material/edit:")
            return
        else:
            response = {"decision": "reject", "actor": actor(), "comment": comment.strip(),
                        "target": "sql" if decision == "The data is wrong" else "report"}
        advance("Working…", workflow.resume, status.request_id, response)


# --------------------------------------------------------------------------- delivered: downloads + catalog
def render_delivered(status) -> None:
    state = status.state
    st.success(f"{state['report']['title']}", title="Delivered", icon=":material/task_alt:")
    with st.container(horizontal=True):
        for item in state.get("deliverables") or []:
            path = Path(item["path"])
            if path.exists():
                st.download_button(f"Download {item['format'].upper()}", data=path.read_bytes(), file_name=path.name,
                                   mime=MIME.get(item["format"]), icon=":material/download:", key=f"dl_{item['format']}")
    if state.get("chart_path") and Path(state["chart_path"]).exists():
        st.image(state["chart_path"], alt=state["report"]["chart"].get("title") or "Report chart", width="stretch")
    render_save_to_catalog(status)


def render_save_to_catalog(status) -> None:
    from src.reporting.freeze import freezable_literals

    st.subheader("Save as a catalog report", anchor=False)
    saved = st.session_state.get("freeze_result")
    if saved and saved["request_id"] == status.request_id:
        st.success(f"Saved as report {saved['report_id']} v{saved['version']}", icon=":material/inventory_2:")
        st.caption(f"Run it without AI: python -m src.runtime.prod_runner run {saved['report_id']} "
                   + " ".join(f"--param {p}=..." for p in saved["parameters"]) + " · or in the PROD app")
        return
    sql = status.state["selected"]["sql"]
    literals = [lit for lit in freezable_literals(sql, workflow.gateway.dialect) if lit["count"] == 1]
    st.caption("PROD users can change the values you turn into parameters. Each must appear once in the SQL; "
               "freezing re-runs the SQL with these defaults and saves only if it reproduces the approved data.")
    starter = pd.DataFrame([{"name": "", "type": lit["type"], "default": lit["value"]} for lit in literals],
                           columns=["name", "type", "default"])
    with st.form("freeze_form", border=False):
        report_id = st.text_input("Report id", placeholder="e.g. top_customers_by_aum",
                                  help="Lower case letters, digits and underscores.")
        title = st.text_input("Title (optional; may use {{ parameter }})")
        st.caption("Parameters: give a name to the values PROD users may change; leave the name empty to keep a value fixed.")
        table = st.data_editor(starter, num_rows="dynamic", hide_index=True, key=f"freeze_params_{status.request_id}",
                               column_config={"name": st.column_config.TextColumn("Name"),
                                              "type": st.column_config.SelectboxColumn(
                                                  "Type", options=["date", "number", "integer", "string", "boolean"]),
                                              "default": st.column_config.TextColumn("Default (value in the SQL)")},
                               alt="Report parameters")
        go = st.form_submit_button("Save to catalog", type="primary", icon=":material/save:")
    if go:
        save_to_catalog(status, report_id.strip(), title.strip() or None, table)


def save_to_catalog(status, report_id: str, title: str | None, table: pd.DataFrame) -> None:
    from src.reporting.catalog import app_reports_dir
    from src.reporting.freeze import freeze_report, load_manifest, parse_parameter

    rows = [r for r in table.to_dict("records") if str(r.get("name") or "").strip()]
    try:
        parameters = [parse_parameter(f"{r['name'].strip()}={r['type']}:{r['default']}") for r in rows]
        manifest = load_manifest(config.path(config.settings.paths.exports_dir), config.app.app_id, status.request_id)
        with st.spinner("Checking that the parameterized SQL reproduces the approved data…"):
            definition, _ = freeze_report(manifest, report_id=report_id, parameters=parameters,
                                          gateway=workflow.gateway, reports_dir=app_reports_dir(config),
                                          actor=actor(), title=title, masking=workflow.gateway.policy.pii_masking)
    except ReportBoxError as error:
        st.error(error.message, title=f"Not saved ({error.code})", icon=":material/error:")
        return
    except ValueError as error:  # e.g. an invalid report id
        st.error(str(error).splitlines()[0], title="Not saved", icon=":material/error:")
        return
    st.session_state.freeze_result = {"request_id": status.request_id, "report_id": definition.report_id,
                                      "version": definition.version, "parameters": [p.name for p in parameters]}
    st.rerun()


# --------------------------------------------------------------------------- page
request_id = st.session_state.get("request_id")
status = workflow.status(request_id) if request_id else None
if status is None or (not status.waiting and status.stage in ("unknown", "running")):
    if request_id and status is not None and status.stage == "unknown":
        st.session_state.request_id = None
    render_new_request()
else:
    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown(f"Request `{status.request_id}`")
        stage_badge(status.stage)
        st.button("New request", icon=":material/add:", on_click=new_request, key="new_request_top")
    if status.stage == "awaiting_clarification":
        render_clarification(status)
    elif status.stage == "escalated":
        render_escalation(status)
    elif status.stage == "awaiting_sql_approval":
        render_sql_review(status)
    elif status.stage == "awaiting_report_approval":
        render_report_review(status)
    elif status.stage == "delivered":
        render_delivered(status)
    elif status.stage == "refused":
        st.error(status.state.get("message", ""), title="Refused", icon=":material/block:")
    else:
        message = status.state.get("message", "")
        (st.error if status.stage == "failed" else st.info)(message or status.stage, title=status.stage.capitalize())
