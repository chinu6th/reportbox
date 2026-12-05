"""Setup page: choose an application or create one for your own business domain.

The product ships with no active application. Nothing about a domain is built in: the name, the
database, the business terms and the data policy all come from what is entered here (src/tools/new_app.py),
the database catalog and the knowledge files. config/apps/ may also hold sample applications.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st
import yaml

from src.config import ROOT, config_dir, list_apps, save_active_app
from src.observability import ReportBoxError
from src.rag.retriever import reset_retriever
from src.tools.new_app import (TERM_KINDS, create_application, database_profiles, draft_dictionary,
                               run_index_builder, suggest_app_id)
from src.ui.support import switch_application

TERM_COLUMNS = ["term", "kind", "maps_to", "synonyms", "definition"]


def app_label(app_id: str) -> str:
    path = config_dir() / "apps" / f"{app_id}.yaml"
    name = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("display_name", app_id)
    return f"{name} ({app_id})"


def activate(app_id: str) -> None:
    save_active_app(app_id)
    switch_application(app_id)
    st.session_state.request_id = None


def render_choose() -> None:
    apps = list_apps()
    if not apps:
        return
    st.markdown("**Use an existing application**")
    with st.container(horizontal=True, vertical_alignment="bottom"):
        chosen = st.selectbox("Application", apps, format_func=app_label, key="setup_choose")
        if st.button("Use this application", icon=":material/check:", key="setup_use"):
            try:
                activate(chosen)
            except ReportBoxError as error:
                st.error(error.message, title=error.code, icon=":material/error:")
            else:
                st.rerun()


def render_create() -> None:
    st.markdown("**Create an application for your domain**")
    db_mode = st.segmented_control("Database", ["New connection", "Existing profile"], default="New connection",
                                   key="setup_db_mode", required=True)
    with st.form("setup_form", border=True):
        name = st.text_input("Application name", key="setup_name", placeholder="e.g. the name of your business area")
        app_id = st.text_input("Application id (optional)", key="setup_id",
                               help="Lower-case letters, digits and _; made from the name when left blank.")
        description = st.text_area("What the business does", key="setup_description", height=100,
                                   placeholder="A few sentences: the business, its main things and measures, "
                                               "and how periods are reported. It becomes the overview knowledge.")
        if db_mode == "Existing profile":
            profile = st.selectbox("Connection profile (config/databases.yaml)", database_profiles(), key="setup_profile")
            connection = None
        else:
            profile = None
            with st.container(horizontal=True):
                host = st.text_input("Host", value="localhost", key="setup_host")
                port = st.number_input("Port", value=5432, step=1, key="setup_port")
                database = st.text_input("Database", key="setup_database")
            with st.container(horizontal=True):
                user = st.text_input("Read-only user", key="setup_user")
                password_env = st.text_input("Password variable in .env", key="setup_password_env",
                                             placeholder="e.g. MY_DB_PASSWORD",
                                             help="Only the variable NAME is stored; put its value in .env.")
                schemas = st.text_input("Schemas (comma-separated)", value="public", key="setup_schemas")
            connection = {"host": host, "port": int(port), "database": database, "user": user,
                          "password_env": password_env.strip(), "schemas": schemas.split(",")}
        st.markdown("**Business terms** (optional now; you can add them to the glossary later)")
        st.caption("kind: measure (a number to total), dimension (a grouping), entity (a thing reported on), "
                   "time (the date that identifies a period). maps_to: schema.table.column, or schema.table.")
        terms = st.data_editor(
            pd.DataFrame(columns=TERM_COLUMNS), num_rows="dynamic", hide_index=True, key="setup_terms",
            column_config={"kind": st.column_config.SelectboxColumn("kind", options=list(TERM_KINDS)),
                           "synonyms": st.column_config.TextColumn("synonyms", help="comma-separated")},
            alt="Business terms of the new application")
        with st.expander("Data policy (optional)", icon=":material/policy:"):
            pii = st.text_area("Personal-data columns (masked in reports)", key="setup_pii",
                               placeholder="table.column, one per line")
            denied = st.text_area("Blocked columns (never queried)", key="setup_denied")
            balances = st.text_area("Balance columns (values at a date; never summed across dates)",
                                    key="setup_balances")
            snapshots = st.text_area("Snapshot date columns (identify one period)", key="setup_snapshots")
        create = st.form_submit_button("Create application", type="primary", icon=":material/add:")
    if create:
        try:
            new_id = (app_id.strip() or suggest_app_id(name))
            create_application(new_id, name, description=description, database_profile=profile,
                               connection=connection, terms=terms.to_dict("records"), pii_columns=pii,
                               denied_columns=denied, balance_columns=balances, snapshot_columns=snapshots,
                               activate=False)
            activate(new_id)
        except ReportBoxError as error:
            st.error(error.message, title=error.code, icon=":material/error:")
        else:
            st.session_state.setup_created = new_id
            st.rerun()


def render_next_steps(app_id: str) -> None:
    st.success(f"Application {app_label(app_id)} is created and active.", icon=":material/check_circle:")
    folder = ROOT / "knowledge" / app_id
    st.markdown(f"Knowledge folder: `{folder.relative_to(ROOT).as_posix()}/`. Two steps make it usable:")
    with st.container(horizontal=True):
        if st.button("1. Draft the data dictionary from the database", icon=":material/database:", key="setup_dict"):
            with st.spinner("Reading the database catalog (read-only)…"):
                try:
                    path = draft_dictionary(app_id)
                    st.success(f"Drafted {path.name}. Review the meanings in it.", icon=":material/description:")
                except Exception as error:  # noqa: BLE001 - a driver error (wrong password, host) is shown as is
                    st.error(str(error), title="The database could not be read", icon=":material/error:")
        if st.button("2. Build the knowledge index", icon=":material/build:", key="setup_index"):
            with st.spinner("Embedding the knowledge files (a separate process)…"):
                try:
                    result = run_index_builder()
                except Exception as error:  # noqa: BLE001 - e.g. a timeout
                    st.error(str(error), title="The index could not be built", icon=":material/error:")
                else:
                    output = (result.stdout or result.stderr or "").strip()[-2000:]
                    if result.returncode == 0:
                        reset_retriever()
                        st.success("Knowledge index built and active.", icon=":material/check:")
                        if output:
                            st.code(output, language=None)
                    else:  # e.g. a missing embedding key
                        st.error(output or f"exit code {result.returncode}", title="The index could not be built",
                                 icon=":material/error:")
    st.caption("Add business terms to glossary.yaml and documents (.md) to the folder at any time, then build the "
               "index again. Reports use only these words and the database.")


st.subheader("Set up your application", anchor=False)
st.caption("ReportBox has no built-in business domain. Choose an application, or create one: its name, database, "
           "business terms and data policy come from you.")
if st.session_state.get("setup_created"):
    render_next_steps(st.session_state.setup_created)
    st.divider()
render_choose()
st.divider()
render_create()
