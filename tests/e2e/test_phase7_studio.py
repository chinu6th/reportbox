"""Phase 7 exit gate (live): scenario 1 through the studio UI with both approvals, then its case log.

Run with: pytest -m llm tests/e2e/test_phase7_studio.py   (a few cents of LLM calls)
"""
import pytest
from streamlit.testing.v1 import AppTest

from src.config import ROOT
from src.observability import setup_logging

pytestmark = [pytest.mark.llm, pytest.mark.db]


def click(at, label):
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception, at.exception


def test_scenario_1_in_the_studio_with_case_log():
    setup_logging()
    at = AppTest.from_file(str(ROOT / "src" / "ui" / "app.py"), default_timeout=300).run()
    assert not at.exception, at.exception
    at.text_input(key="reviewer").set_value("e2e-reviewer")
    at.text_area(key="req_text").set_value("Top 10 customers by AUM at the end of 2024 with AUM above 10 million")
    click(at, "Start")
    assert any("SELECT" in c.value.upper() for c in at.code), [e.value for e in at.error]
    click(at, "Approve")                                   # SQL approval
    assert any(e.label.startswith("Verification: 11 of 11") for e in at.expander)
    click(at, "Approve")                                   # report approval
    assert at.success and len(at.get("download_button")) == 3

    at.switch_page("app_pages/case_log.py").run()
    assert not at.exception, at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Status"] == "delivered" and int(metrics["LLM calls"]) >= 5
    steps = at.dataframe[0].value
    assert {"interpret", "ground", "generate_sql", "approve_sql", "execute", "visualize", "verify",
            "approve_report", "deliver"} <= set(steps["step"])
    assert steps["duration_ms"].notna().all()
    captions = " ".join(c.value for c in at.caption)
    assert "visualizer.spec" in captions and "openai:" in captions and "index v" in captions
