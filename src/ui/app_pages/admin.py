"""Admin page (read-only): effective configuration, knowledge index, database adapter, prompts, catalog."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.config import get_config, secret_status
from src.observability import ReportBoxError
from src.ui.brand import page_header
from src.ui.support import get_workflow

config = get_config()
if (principal := st.session_state.get("principal")) is not None:
    from src.ui.access import require_page

    require_page(principal, "administer", "this page")
page_header("Admin", ":material/admin_panel_settings:",
            "Configuration, knowledge index, database, prompts and the report catalog, as the running studio sees them.")
st.caption("Read-only. Change settings in config/, prompts in prompts/, the index with "
           "python -m src.rag.build_index, and the catalog with the freeze and report_catalog tools.")

view = st.segmented_control("Section", ["Configuration", "Knowledge index", "Database", "Prompts", "Report catalog"],
                            default="Configuration", key="admin_view", required=True, label_visibility="collapsed")

if view == "Configuration":
    app = config.app
    st.markdown(f"**{app.display_name}** (`{app.app_id}`) · environment **{config.settings.environment}** · "
                f"database profile `{app.database_profile}` · prompt set `{app.prompt_set}`")
    agents = []
    for agent in sorted(config.llm.agents):
        profile = config.llm.for_agent(agent)
        agents.append({"agent": agent, "provider": profile.provider, "model": profile.model,
                       "temperature": profile.temperature, "max_tokens": profile.max_tokens,
                       "timeout_s": profile.timeout_s, "retries": profile.retries})
    st.markdown("**LLM per agent**" + ("" if config.llm.enabled else " (disabled)"))
    st.dataframe(pd.DataFrame(agents), hide_index=True, alt="Resolved LLM profile per agent")
    st.markdown("**Secrets referenced by the configuration** (values are never shown)")
    st.dataframe(pd.DataFrame([{"variable": k, "set": v} for k, v in secret_status(config).items()]),
                 hide_index=True, alt="Secret variables and whether they are set")
    with st.expander("Effective configuration (all files merged with environment overrides)", icon=":material/tune:"):
        st.json(config.model_dump(mode="json", exclude={"root"}), expanded=1)

elif view == "Knowledge index":
    from src.rag.store import read_manifest

    manifest = read_manifest(config) or {}
    active = manifest.get("active_version")
    if not active:
        st.warning("No active index. Build it offline: python -m src.rag.build_index", icon=":material/warning:")
    else:
        try:
            retriever = get_workflow(config.app.app_id).retriever
            info = retriever.info() if hasattr(retriever, "info") else None
        except ReportBoxError as error:
            st.error(error.message, title=error.code, icon=":material/error:")
            info = None
        if info:
            with st.container(horizontal=True):
                st.metric("Active version", info["version"], border=True)
                st.metric("Chunks", info["chunk_count"], border=True)
                st.metric("Sources", len(info["sources"]), border=True)
                st.metric("Changed since build", len(info["stale_sources"]), border=True)
            st.caption(f"Built {info['built_at']} with {info['embedding']['provider']}:{info['embedding']['model']} · "
                       f"chunks by type: {info['doc_types']}")
            if info["stale_sources"]:
                st.warning("Knowledge files changed since this index was built; the running app keeps using it "
                           "until an offline rebuild: " + ", ".join(info["stale_sources"]), icon=":material/update:")
        st.markdown("**Versions**")
        st.dataframe(pd.DataFrame([{"version": v["version"], "active": v["version"] == active, "built_at": v["built_at"],
                                    "chunks": v["chunk_count"]} for v in manifest.get("versions", [])]),
                     hide_index=True, alt="Knowledge index versions")

elif view == "Database":
    profile = config.database()
    st.markdown(f"Adapter **{profile.adapter}** · database `{profile.database}` · user `{profile.user}` · "
                f"schemas {profile.schemas} · max rows {profile.max_rows:,} · timeout {profile.statement_timeout_ms:,} ms")
    try:
        with st.spinner("Asking the MCP database server…"):
            caps = get_workflow(config.app.app_id).gateway.capabilities()
        st.dataframe(pd.DataFrame([{"capability": k, "value": str(v)} for k, v in caps.items()]),
                     hide_index=True, alt="Database adapter capabilities")
    except ReportBoxError as error:
        st.error(error.message, title=error.code, icon=":material/error:")

elif view == "Prompts":
    from src.llm import get_prompt_registry

    registry = get_prompt_registry(config)
    rows = []
    for prompt_id in registry.ids():
        loaded = registry.get(prompt_id)
        rows.append({"prompt": prompt_id, "version": loaded.template.version, "set": loaded.prompt_set,
                     "sha256": loaded.sha256[:12], "file": str(loaded.path.relative_to(config.root))})
    st.dataframe(pd.DataFrame(rows), hide_index=True, alt="Loaded prompt templates")

else:
    from src.reporting.catalog import app_reports_dir, list_reports

    catalog = list_reports(app_reports_dir(config))
    if not catalog:
        st.info("No frozen reports yet. Save one from the Studio after delivery.", icon=":material/inventory_2:")
    else:
        st.dataframe(pd.DataFrame(catalog), hide_index=True, alt="Frozen report catalog")
