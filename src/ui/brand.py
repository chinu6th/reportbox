"""ReportBox look and feel shared by the studio and the PROD app: logo, page headers, progress steps.

Imports Streamlit only, so the PROD app can use it without reaching workflow or LLM code.
"""
from __future__ import annotations

from pathlib import Path

import streamlit as st

ASSETS = Path(__file__).parent / "assets"

# Progress shown above an open request: each workflow stage maps to the step it is on.
STEPS = [("Request", ":material/edit_note:"), ("SQL review", ":material/fact_check:"),
         ("Report review", ":material/verified:"), ("Delivered", ":material/task_alt:")]
STAGE_STEP = {"awaiting_clarification": 0, "escalated": 0, "refused": 0, "awaiting_sql_approval": 1,
              "awaiting_report_approval": 2, "delivered": 3}


def brand_logo() -> None:
    """The ReportBox logo in the sidebar and header; the mark alone when the sidebar is collapsed."""
    dark = st.context.theme.type == "dark"
    st.logo(ASSETS / ("logo_dark.svg" if dark else "logo_light.svg"), size="large",
            icon_image=ASSETS / "mark.svg")


def page_header(title: str, icon: str, caption: str) -> None:
    st.title(title, anchor=False, icon=icon)
    st.caption(caption)


def workflow_stepper(stage: str) -> None:
    """Request -> SQL review -> Report review -> Delivered, with the current step highlighted."""
    current = STAGE_STEP.get(stage, 0)
    stopped = stage in ("escalated", "refused", "cancelled", "failed")
    with st.container(horizontal=True, gap="small", vertical_alignment="center"):
        for index, (label, icon) in enumerate(STEPS):
            if index < current or stage == "delivered":
                st.badge(label, icon=":material/check_circle:", color="green")
            elif index == current:
                st.badge(label, icon=":material/error:" if stopped else icon, color="orange" if stopped else "primary")
            else:
                st.badge(label, icon=icon, color="gray")
            if index < len(STEPS) - 1:
                st.markdown(":gray[:material/chevron_right:]", width="content")
