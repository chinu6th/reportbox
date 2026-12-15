"""PROD catalog app: pick a frozen report, fill its parameters, run it, download the PDF/CSV/XLSX.

    streamlit run src/ui/prod_app.py

No LLM, RAG, agent or workflow code is imported (tests/unit/test_architecture.py checks the whole
import graph). Everything shown comes from the frozen definition and the database.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.contracts import ParameterSpec  # noqa: E402
from src.observability import ReportBoxError, setup_logging  # noqa: E402
from src.reporting.narrative import render_title  # noqa: E402
from src.runtime.prod_runner import ProdRunner  # noqa: E402
from src.config import load_settings  # noqa: E402
from src.ui.access import current_principal, render_account  # noqa: E402
from src.ui.brand import ASSETS, brand_logo  # noqa: E402

MIME = {"pdf": "application/pdf", "csv": "text/csv",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
ICONS = {"pdf": ":material/picture_as_pdf:", "csv": ":material/table_view:", "xlsx": ":material/grid_on:"}

st.set_page_config(page_title="ReportBox reports", page_icon=str(ASSETS / "mark.svg"), layout="wide")
brand_logo()
principal = current_principal(load_settings())   # any role may run approved reports


@st.cache_resource
def get_runner() -> ProdRunner:
    """One runner per server process: it holds the MCP database session."""
    setup_logging()
    return ProdRunner()


def parameter_input(spec: ParameterSpec):
    key = f"param_{spec.name}"
    label = spec.name.replace("_", " ").capitalize()
    if spec.allowed_values:
        options = list(spec.allowed_values)
        index = options.index(spec.default) if spec.default in options else 0
        return st.selectbox(label, options, index=index, key=key)
    if spec.type == "date":
        return st.date_input(label, value=dt.date.fromisoformat(str(spec.default)) if spec.default else None, key=key)
    if spec.type == "integer":
        return st.number_input(label, value=int(spec.default or 0), step=1, key=key,
                               min_value=int(spec.minimum) if spec.minimum is not None else None,
                               max_value=int(spec.maximum) if spec.maximum is not None else None)
    if spec.type == "number":
        return st.number_input(label, value=float(spec.default or 0), key=key, format="%.2f",
                               min_value=spec.minimum, max_value=spec.maximum)
    if spec.type == "boolean":
        return st.toggle(label, value=bool(spec.default), key=key)
    return st.text_input(label, value=str(spec.default or ""), key=key)


st.title("ReportBox reports", anchor=False, icon=":material/library_books:")
st.caption("Approved, frozen reports. Pick one, set its values and run it. They run exactly as approved: no AI is used here.")

try:
    runner = get_runner()
    catalog = runner.catalog()
except ReportBoxError as error:
    st.error(error.message, title=f"ReportBox cannot start ({error.code})", icon=":material/error:")
    st.stop()

if not catalog:
    st.info("No reports have been frozen for this application yet.", title="Empty catalog",
            icon=":material/inventory_2:")
    st.stop()

with st.sidebar:
    render_account(principal)
    st.metric("Reports in the catalog", len(catalog))
    with st.container(horizontal=True, gap="small"):
        st.badge("PROD", icon=":material/deployed_code:", color="primary")
        st.badge("No AI", icon=":material/block:", color="violet")
        st.badge("Read-only", icon=":material/lock:", color="green")
    st.space("large")
    st.caption(":material/verified_user: Each report was approved by a person and is checked "
               "(SHA-256) before every run.")

labels = {entry["report_id"]: f"{entry['title']} ({entry['report_id']})" for entry in catalog}
with st.container(horizontal=True, vertical_alignment="bottom"):
    report_id = st.selectbox("Report", list(labels), format_func=labels.get, key="report_id")
    entry = next(e for e in catalog if e["report_id"] == report_id)
    version = st.segmented_control("Version", entry["versions"], default=entry["active"], key=f"version_{report_id}") \
        if len(entry["versions"]) > 1 else entry["active"]

try:
    definition = runner.load(report_id, version or entry["active"])
except ReportBoxError as error:
    st.error(error.message, title=error.code, icon=":material/gpp_bad:")
    st.stop()

with st.container(border=True):
    defaults = {p.name: p.default for p in definition.parameters}
    st.markdown(f"**{render_title(definition.title, defaults)}** · v{definition.version}"
                + (" · :green-badge[active]" if definition.version == entry["active"] else ""))
    if definition.description:
        st.caption(definition.description)
    approvers = ", ".join(f"{a.kind} by {a.actor}" for a in definition.approvals if a.decision == "approve")
    st.caption(f"Approved: {approvers or '-'} · frozen by {definition.frozen_by or '-'} · "
               f"SQL {definition.sql_hash[:12]}")

with st.form("parameters", border=True):
    values = {spec.name: parameter_input(spec) for spec in definition.parameters}
    if not definition.parameters:
        st.caption("This report has no parameters.")
    submitted = st.form_submit_button("Run report", type="primary", icon=":material/play_arrow:")

if submitted:
    params = {name: (value.isoformat() if isinstance(value, dt.date) else value) for name, value in values.items()}
    try:
        with st.spinner("Running the frozen report…"):
            run = runner.run(report_id, params, version=definition.version, actor=principal.id if principal.signed_in else "prod-ui")
    except ReportBoxError as error:
        st.session_state.pop("last_run", None)
        st.error(error.message, title=f"Run refused ({error.code})", icon=":material/block:")
    else:
        st.session_state["last_run"] = {
            "report_id": report_id, "version": definition.version, "request_id": run.request_id,
            "parameters": run.parameters, "narrative": run.narrative, "chart_paths": run.chart_paths,
            "columns": run.columns, "rows": run.rows, "files": run.files,
            "checks": [c.model_dump() for c in run.verification.checks],
        }

last = st.session_state.get("last_run")
if last and last["report_id"] == report_id:
    checks = pd.DataFrame([{"check": c["name"], "passed": c["passed"], "detail": c["detail"]} for c in last["checks"]])
    passed = int(checks["passed"].sum()) if len(checks) else 0
    with st.container(horizontal=True):
        st.metric("Rows", f"{len(last['rows']):,}", border=True)
        st.metric("Version", f"v{last['version']}", border=True)
        st.metric("Checks passed", f"{passed} of {len(checks)}", border=True)
    st.success(last["narrative"], title=f"Run {last['request_id']}", icon=":material/check_circle:")
    with st.container(horizontal=True):
        for item in last["files"]:
            path = Path(item["path"])
            st.download_button(f"Download {item['format'].upper()}", data=path.read_bytes(), file_name=path.name,
                               mime=MIME[item["format"]], icon=ICONS[item["format"]], key=f"dl_{item['format']}")
    charts = [p for p in last.get("chart_paths", []) if Path(p).exists()]
    for index, chart in enumerate(charts):
        st.image(chart, alt=f"Chart {index + 1} of {len(charts)} of this run", width="stretch")
    frame = pd.DataFrame(last["rows"], columns=last["columns"])
    st.dataframe(frame, hide_index=True, alt="Result rows of this run")
    with st.expander(f"Invariants: {passed} of {len(checks)} passed", icon=":material/verified:"):
        st.dataframe(checks, hide_index=True, alt="Invariant checks for this run")
