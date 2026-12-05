"""ReportBox studio (DEV/UAT): author reports with the agent workflow, inspect cases, view the setup.

    streamlit run src/ui/app.py

Pages: Studio (request -> clarification -> SQL review -> report review -> downloads -> save to
catalog), Case log (any request's timeline), Admin (read-only configuration and status) and Setup
(choose or create the application for your domain). With no application set up, only Setup is shown.
The PROD catalog app is separate: streamlit run src/ui/prod_app.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_config, list_apps  # noqa: E402
from src.observability import ReportBoxError, setup_logging  # noqa: E402

st.set_page_config(page_title="ReportBox studio", page_icon=":material/query_stats:", layout="wide")
st.logo(Path(__file__).parent / "assets" / "reportbox_logo.png", size="large")

SETUP = st.Page("app_pages/setup.py", title="Setup", icon=":material/tune:",
                help="Choose the application, or create one for your own business domain.")
NEEDS_SETUP = ("RB-CFG-006", "RB-CFG-004")  # no application yet, or the chosen one was removed

st.session_state.setdefault("request_id", None)
try:
    config = get_config()
    setup_logging()
except ReportBoxError as error:
    if error.code not in NEEDS_SETUP:
        st.error(error.message, title=f"ReportBox cannot start ({error.code})", icon=":material/error:")
        st.stop()
    st.navigation([SETUP], position="hidden").run()
    st.stop()

if config.settings.environment == "prod":
    st.error("This is the authoring studio. In PROD run the catalog app: streamlit run src/ui/prod_app.py",
             title="Studio is disabled in PROD", icon=":material/block:")
    st.stop()

with st.sidebar:
    apps = list_apps()
    chosen = st.selectbox("Application", apps, index=apps.index(config.app.app_id), key="app_choice",
                          help="Switching reloads the database connection and knowledge index for everyone "
                               "using this studio server; open requests of the old application are dropped.")
    if chosen != config.app.app_id:
        from src.ui.support import switch_application

        switch_application(chosen)
        st.session_state.request_id = None
        st.rerun()
    st.caption(f"{config.app.display_name} · {config.settings.environment.upper()}")
    st.text_input("Your name (recorded on approvals)", key="reviewer", placeholder="e.g. alice",
                  persist_state="session")
    if st.session_state.request_id:
        st.caption(f"Current request: `{st.session_state.request_id}`")

page = st.navigation(
    [
        st.Page("app_pages/studio.py", title="Studio", icon=":material/edit_note:", default=True,
                help="Ask for a report in plain language or from a BRD, answer questions, approve the SQL "
                     "and the verified report, download it and save it to the catalog."),
        st.Page("app_pages/case_log.py", title="Case log", icon=":material/timeline:",
                help="Step-by-step timeline of any request: durations, versions, evidence, SQL candidates, "
                     "approvals, verification and errors."),
        st.Page("app_pages/admin.py", title="Admin", icon=":material/settings:",
                help="Read-only view of the effective configuration, knowledge index, database adapter, "
                     "prompt versions and report catalog."),
        SETUP,
    ],
    position="top",
)
page.run()
