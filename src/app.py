from pathlib import Path
import sys

import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.observability import ReportBoxError, setup_logging

st.set_page_config(page_title="ReportBox", layout="wide")
try:
    setup_logging()
except ReportBoxError as error:
    st.error(f"ReportBox cannot start: {error}")
    st.stop()

from src.intake import extract_document  # noqa: E402
from src.models import BusinessRequirement  # noqa: E402
from src.observability import Event, log_event, new_request_id, request_context  # noqa: E402
from src.pipeline import ReportPipeline  # noqa: E402
from src.rag import get_retriever  # noqa: E402
from src.report import export_csv, export_excel, export_pdf  # noqa: E402

st.title("ReportBox")


def current_request():
    """Context for the active request; its id survives Streamlit reruns."""
    return request_context(st.session_state.get("request_id"))


tab_report, tab_knowledge = st.tabs(["Generate report", "Knowledge index"])

if "report_result" not in st.session_state:
    st.session_state.report_result = None
if "report_approved" not in st.session_state:
    st.session_state.report_approved = False

with tab_knowledge:
    # Read-only (P4): the index is built offline with `python -m src.rag.build_index`.
    try:
        info = get_retriever().info()
    except ReportBoxError as error:
        st.error(str(error))
    else:
        st.write(f"Active index version **{info['version']}**, built {info['built_at']}, "
                 f"{info['chunk_count']} chunks, embeddings {info['embedding']['provider']}:{info['embedding']['model']}")
        st.json(info["doc_types"])
        st.dataframe(pd.DataFrame(info["sources"]), use_container_width=True)
        if info["stale_sources"]:
            st.warning("Knowledge files changed since this index was built (rebuild offline, then restart): "
                       + ", ".join(info["stale_sources"]))

with tab_report:
    title = st.text_input("Report title")
    upload = st.file_uploader("Optional: upload a requirement document (BRD)", type=["docx", "pdf", "txt", "md"])
    if upload is not None and st.session_state.get("upload_sha") != upload.file_id:
        try:
            document = extract_document(upload.name, upload.getvalue())
        except ReportBoxError as error:
            st.error(str(error))
        else:
            st.session_state.upload_sha = upload.file_id
            st.session_state.requirement_text = document.text
            st.session_state.requirement_source = "document"
            for warning in document.warnings:
                st.warning(warning)
            st.info(f"Extracted {document.char_count} characters from {document.filename}. "
                    "Review and edit the text below before generating; it is used as business intent only.")
    requirement = st.text_area(
        "Business requirement",
        key="requirement_text",
        placeholder="Show monthly revenue for 2024 by region",
        height=200,
    )
    source = st.session_state.get("requirement_source", "prompt") if upload is not None else "prompt"

    if st.button("Generate", type="primary"):
        if not title or not requirement:
            st.warning("Enter both a title and a business requirement.")
        else:
            st.session_state.request_id = new_request_id()
            with st.spinner("Planning, retrieving, and generating SQL candidates..."), current_request():
                log_event(Event.REQUEST_RECEIVED, title, source=source, chars=len(requirement))
                try:
                    result = ReportPipeline().run(
                        BusinessRequirement(title, requirement, source)
                    )
                except Exception as error:
                    st.error(f"{error} (request {st.session_state.request_id})")
                    st.stop()
            st.session_state.report_result = result
            st.session_state.report_approved = False

    result = st.session_state.report_result
    if result:
        st.caption(f"Request ID: {st.session_state.get('request_id', '-')}")
        st.subheader("SQL review")
        st.code(result.sql, language="sql")
        for candidate in result.candidates:
            status = "PASS" if candidate["pass"] else "PRUNED"
            st.caption(
                f"{candidate['candidate_id']} - {status} "
                f"(score {candidate['score']}): {candidate['pruning_reason'] or 'validated'}"
            )

        if not result.sql_approved:
            if st.button("Approve SQL and execute"):
                with st.spinner("Validating and executing approved SQL..."), current_request():
                    try:
                        st.session_state.report_result = ReportPipeline().approve_sql(result)
                    except Exception as error:
                        st.error(str(error))
                        st.stop()
                st.rerun()
        else:
            st.success("SQL approved and executed")

        result = st.session_state.report_result
        if result.data:
            st.subheader(result.report.get("title", title))
            st.write(result.report.get("summary", ""))
            for insight in result.report.get("insights", []):
                st.write(f"- {insight}")

            frame = pd.DataFrame(result.data)
            chart_type = result.report.get("chart_type", "table")
            numeric = frame.select_dtypes(include="number")
            if chart_type in {"bar", "line"} and len(frame.columns) >= 2 and not numeric.empty:
                x = next((column for column in frame.columns if column not in numeric.columns), frame.columns[0])
                y = numeric.columns[0]
                if chart_type == "line":
                    st.line_chart(frame, x=x, y=y)
                else:
                    st.bar_chart(frame, x=x, y=y)
            st.dataframe(frame, use_container_width=True)

            verification = result.verification
            if verification:
                if verification["passed"]:
                    st.success("Independent verification passed")
                else:
                    st.error("Independent verification failed")
                    for issue in verification["issues"]:
                        st.write(f"- {issue}")

            if not st.session_state.report_approved:
                if st.button("Approve final report"):
                    if result.approved and result.verification.get("passed"):
                        try:
                            with current_request():
                                st.session_state.report_result = ReportPipeline().approve_report(result)
                            st.session_state.report_approved = True
                            st.rerun()
                        except Exception as error:
                            st.error(str(error))
                    else:
                        st.error("Final approval blocked until automated verification passes")

        if st.session_state.report_approved:
            st.success("Final report approved")
            if st.button("Export deliverables"):
                artifacts = {
                    "CSV": export_csv(result, Path("exports/csv")),
                    "Excel": export_excel(result, Path("exports/excel")),
                    "PDF": export_pdf(result, Path("exports/pdf")),
                }
                for name, path in artifacts.items():
                    st.write(f"{name}: {path}")
