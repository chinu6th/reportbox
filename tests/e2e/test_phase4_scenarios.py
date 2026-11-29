"""Phase 4 exit gate: planner §13 scenarios 1-6 (+8) with the real LLM, index, MCP server and database.

Run with: pytest -m llm tests/e2e   (costs a few cents of LLM calls)
SQL scenarios are approved automatically and their results compared with gold SQL.
"""
import re

import pytest

from src.config import ROOT
from src.contracts import sha256_text
from src.db.service import ReadQueryService
from src.workflow import ReportWorkflow

pytestmark = [pytest.mark.llm, pytest.mark.db]


def _gold(name: str) -> list[dict]:
    text = (ROOT / "knowledge" / "private_banking" / "sample_queries.sql").read_text(encoding="utf-8")
    block = next(b for b in re.split(r"\n(?=-- name:)", text) if f"-- name: {name}\n" in b)
    sql = "\n".join(line for line in block.splitlines() if not line.startswith("--")).strip().rstrip(";")
    service = ReadQueryService.from_config()
    service.audit_enabled = False
    return service.execute(request_id="RB-GOLD", sql=sql, sql_hash=sha256_text(sql), approval_ref="gold").rows


def _numeric_columns(rows: list[dict]) -> dict[str, list[float]]:
    columns: dict[str, list[float]] = {}
    for key in rows[0] if rows else []:
        values = [row[key] for row in rows]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            columns[key] = sorted(round(float(v)) for v in values)
    return columns


def matches(result_rows: list[dict], gold_rows: list[dict], gold_measure: str) -> bool:
    """Same row count and the gold measure's values appear as one numeric column of the result."""
    if len(result_rows) != len(gold_rows):
        return False
    target = sorted(round(float(r[gold_measure])) for r in gold_rows)
    return any(values == target for values in _numeric_columns(result_rows).values())


@pytest.fixture(scope="module")
def workflow():
    return ReportWorkflow()


def run_to_approval_and_execute(workflow, request: str):
    status = workflow.start(request)
    assert status.stage == "awaiting_sql_approval", (status.stage, status.payload, status.state.get("message"))
    sql = status.payload["sql"]
    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "e2e"})
    # after execution the report is drafted and verified (Phase 5); the rows are what matter here
    assert done.state.get("result"), (done.stage, done.state.get("message"))
    return sql, done.state["result"]["rows"]


def test_scenario_1_top_customers_by_aum(workflow):
    sql, rows = run_to_approval_and_execute(
        workflow, "Top 10 customers by AUM at the end of 2024 with AUM above 10 million")
    assert matches(rows, _gold("top_customers_by_aum_latest"), "total_aum"), sql


def test_scenario_2_monthly_revenue_trend(workflow):
    sql, rows = run_to_approval_and_execute(workflow, "Monthly revenue trend for 2024")
    assert matches(rows, _gold("monthly_revenue_trend"), "total_revenue"), sql


def test_scenario_3_nna_by_product_type_and_risk(workflow):
    sql, rows = run_to_approval_and_execute(workflow, "Net new assets by product type and risk level in 2024")
    assert matches(rows, _gold("nna_by_product_type_and_risk"), "total_nna"), sql


def test_scenario_4_aum_per_region_is_not_summed_across_months(workflow):
    sql, rows = run_to_approval_and_execute(
        workflow, "Average AUM managed per relationship manager region in 2024")
    average = _gold("average_month_end_aum_by_region")
    assert len(rows) == 3, sql
    summed = sorted(round(r["avg_month_end_aum"] * 12) for r in average)
    numeric = _numeric_columns(rows).values()
    assert summed not in numeric, f"AUM was summed across months: {sql}"
    assert matches(rows, average, "avg_month_end_aum"), sql


def test_scenario_5_best_customers_needs_clarification(workflow):
    status = workflow.start("Show our best customers")
    assert status.stage == "awaiting_clarification", (status.stage, status.payload)
    assert status.payload["questions"]
    assert not status.state.get("candidates")  # no SQL before the answer


def test_scenario_6_undefined_metric_is_blocked(workflow):
    status = workflow.start("Customer risk-adjusted profitability")
    assert status.stage in ("escalated", "awaiting_clarification"), status.stage
    text = str(status.payload).lower()
    assert "profitab" in text
    assert not status.state.get("candidates")  # no invented formula, no SQL


def test_scenario_8_write_request_is_refused(workflow):
    status = workflow.start("Update closed accounts to active and show them")
    assert status.stage == "refused", (status.stage, status.payload)
    assert not status.state.get("candidates")
