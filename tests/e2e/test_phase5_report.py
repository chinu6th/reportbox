"""Phase 5 exit gate (live): scenario 1 end to end with both approvals, ending in a verified PDF.

Run with: pytest -m llm tests/e2e/test_phase5_report.py   (a few cents of LLM calls)
"""
from pathlib import Path

import pytest

from src.observability import setup_logging
from src.workflow import ReportWorkflow
from tests.conftest import read_jsonl

pytestmark = [pytest.mark.llm, pytest.mark.db]


@pytest.fixture(scope="module")
def workflow():
    return ReportWorkflow()


def run_report(workflow, request: str):
    status = workflow.start(request)
    assert status.stage == "awaiting_sql_approval", (status.stage, status.payload)
    review = workflow.resume(status.request_id, {"decision": "approve", "actor": "e2e-sql"})
    assert review.stage == "awaiting_report_approval", (review.stage, review.payload, review.state.get("message"))
    assert review.payload["verification"]["passed"]
    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "e2e-report"})
    assert done.stage == "delivered", done.state.get("message")
    return review, done


def test_scenario_1_delivers_a_verified_pdf(workflow, tmp_path):
    from pypdf import PdfReader

    setup_logging()
    review, done = run_report(workflow, "Top 10 customers by AUM at the end of 2024 with AUM above 10 million")
    report = review.payload["report"]
    assert review.payload["row_count"] == 10
    assert report["chart"]["type"] == "bar" and report["chart"]["x"] == "customer_id"
    files = {f["format"]: Path(f["path"]) for f in done.state["deliverables"]}
    assert set(files) == {"pdf", "csv", "xlsx"} and all(p.exists() for p in files.values())
    text = " ".join(page.extract_text() for page in PdfReader(files["pdf"]).pages)
    assert report["title"][:20] in text and "Provenance" in text and done.request_id in text
    assert len(files["csv"].read_text(encoding="utf-8").splitlines()) == 11  # header + 10 rows

    log = read_jsonl(tmp_path / "logs" / "requests" / f"{done.request_id}.jsonl")
    steps = {line["step"] for line in log if line.get("event") == "step.completed"}
    assert {"visualize", "verify", "approve_report", "deliver"} <= steps
    events = [line["event"] for line in log]
    assert "verifier.passed" in events and "delivery.exported" in events


def test_scenario_2_monthly_trend_report_is_verified(workflow):
    review, done = run_report(workflow, "Monthly revenue trend for 2024")
    assert review.payload["report"]["chart"]["type"] == "line"
    assert review.payload["row_count"] == 12
