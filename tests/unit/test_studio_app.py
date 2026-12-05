"""Phase 7: the DEV/UAT studio driven headlessly with Streamlit AppTest (scripted LLM, in-memory database).
Scenario 1 end to end: request -> SQL approval -> report approval -> downloads -> save to catalog,
then its case log and the admin page."""
import pytest
from streamlit.testing.v1 import AppTest

from src.config import ROOT
from src.ui import support
from tests.unit.test_workflow import GOOD_SQL, env  # noqa: F401  (fixture)

APP = str(ROOT / "src" / "ui" / "app.py")


@pytest.fixture
def studio(env):  # noqa: F811
    workflow, model, adapter = env()
    support.WORKFLOW_FACTORY = lambda: workflow
    support.get_workflow.clear()
    yield AppTest.from_file(APP, default_timeout=90), workflow, model, adapter
    support.WORKFLOW_FACTORY = lambda: support.ReportWorkflow(config=support.get_config())
    support.get_workflow.clear()


def submit(at, label):
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception, at.exception


def test_scenario_1_through_the_studio(studio, tmp_path):
    at, workflow, model, adapter = studio
    at.run()
    assert not at.exception, at.exception
    at.text_input(key="reviewer").set_value("alice")
    at.text_area(key="req_text").set_value("Top 10 customers by AUM")
    submit(at, "Start")

    request_id = at.session_state.request_id
    assert workflow.status(request_id).stage == "awaiting_sql_approval"
    assert any(GOOD_SQL in c.value for c in at.code)
    assert any("Evidence from the knowledge base" in e.label for e in at.expander)
    submit(at, "Approve")

    assert workflow.status(request_id).stage == "awaiting_report_approval"
    assert at.subheader[0].value == "AUM by segment"
    submit(at, "Approve")

    status = workflow.status(request_id)
    assert status.stage == "delivered"
    approvals = [(a["kind"], a["actor"]) for a in status.state["approvals"]]
    assert approvals == [("sql", "alice"), ("report", "alice")]
    assert len(at.get("download_button")) == 3  # PDF, CSV, XLSX
    assert at.success and at.success[0].value == "AUM by segment"

    report_id = next(t for t in at.text_input if t.label == "Report id")
    report_id.set_value("aum_by_segment")
    submit(at, "Save to catalog")
    assert any("Saved as report aum_by_segment v1.0.0" in s.value for s in at.success)

    at.switch_page("app_pages/case_log.py").run()
    assert not at.exception, at.exception
    assert at.selectbox(key="case_request_id").value == request_id
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Status"] == "delivered"
    steps = at.dataframe[0].value
    assert {"interpret", "ground", "generate_sql", "approve_sql", "execute", "visualize", "verify",
            "approve_report", "deliver"} <= set(steps["step"])
    assert steps["duration_ms"].notna().all()
    assert any("visualizer.spec 1.3.0" in c.value for c in at.caption)  # prompt versions
    assert any("fake:scripted" in c.value for c in at.caption)         # model per agent

    at.switch_page("app_pages/admin.py").run()
    assert not at.exception, at.exception
    for section in ("Knowledge index", "Database", "Prompts", "Report catalog"):
        at.segmented_control(key="admin_view").set_value(section).run()
        assert not at.exception, (section, at.exception)
    assert "aum_by_segment" in set(at.dataframe[0].value["report_id"])


def test_clarification_and_refusal_in_the_studio(studio):
    at, workflow, model, adapter = studio
    from tests.unit.test_workflow import INTERPRET_OK

    model.routes["interpret_request"] = [dict(INTERPRET_OK, ambiguities=["Which measure?"], measures=[]), INTERPRET_OK]
    at.run()
    at.text_area(key="req_text").set_value("Show our best customers")
    submit(at, "Start")
    assert at.info and "ambiguous" in at.info[0].value
    at.text_input(key="clar_0_1").set_value("AUM")
    submit(at, "Send answers")
    assert workflow.status(at.session_state.request_id).stage == "awaiting_sql_approval"

    submit(at, "New request")
    model.routes["interpret_request"] = [dict(INTERPRET_OK, is_write_request=True, refusal_reason="Writes are not allowed")]
    at.text_area(key="req_text").set_value("Delete closed accounts")
    submit(at, "Start")
    assert at.error and "Writes are not allowed" in at.error[0].value


def test_an_escalation_explains_what_to_change_and_offers_a_wording(env):  # noqa: F811
    bad = {"drafts": [{"sql": "DROP TABLE public.dim_customer", "rationale": "x", "assumptions": []}]}
    workflow, model, adapter = env({"draft_sql": bad, "repair_sql": {"sql": "DELETE FROM public.dim_customer",
                                                                      "rationale": "x", "assumptions": []}})
    support.WORKFLOW_FACTORY = lambda: workflow
    support.get_workflow.clear()
    try:
        at = AppTest.from_file(APP, default_timeout=90)
        at.run()
        at.text_input(key="reviewer").set_value("alice")
        at.text_area(key="req_text").set_value("Top customers")
        submit(at, "Start")
        request_id = at.session_state.request_id
        assert workflow.status(request_id).stage == "escalated"
        assert "candidate queries were written and checked" in at.warning[0].value
        markdown = " ".join(m.value for m in at.markdown)
        assert "What to change" in markdown and "valid read-only query" in markdown
        assert "How the request was read" in markdown
        suggestion = workflow.status(request_id).payload["diagnosis"]["suggestion"]
        assert any(c.value == suggestion for c in at.code)
        submit(at, "Use this wording")
        assert at.text_area(key=f"rephrase_{request_id}").value == suggestion
        assert any("Technical details" in e.label for e in at.expander)
    finally:
        support.WORKFLOW_FACTORY = lambda: support.ReportWorkflow(config=support.get_config())
        support.get_workflow.clear()


def test_any_wording_becomes_a_valid_report_id_and_errors_name_the_field():
    from pydantic import ValidationError

    from src.contracts import ParameterSpec
    from src.ui.support import to_report_id, validation_message

    assert to_report_id("My Report") == "my_report"
    assert to_report_id("  Sales by Region (2024)! ") == "sales_by_region_2024"
    assert to_report_id("2024 plan") == "report_2024_plan" and to_report_id("") == "report"
    with pytest.raises(ValidationError) as error:
        ParameterSpec(name="As Of", type="date")
    assert validation_message(error.value).startswith("name: String should match pattern")
