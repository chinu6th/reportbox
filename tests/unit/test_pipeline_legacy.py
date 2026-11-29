"""Prototype pipeline (replaced in Phases 4-5): models, approval guards, export guards."""
from pathlib import Path

import pytest

from src.contracts import sha256_text
from src.db import set_gateway
from src.db.adapters import register_adapter
from src.db.gateway import DatabaseGateway
from src.db.service import ReadQueryService
from src.models import BusinessRequirement, ExecutionPlan, ReportResult
from src.observability import ReportBoxError
from src.safety import Policy
from tests.fakes import FakeAdapter, LocalClient


@pytest.fixture
def fake_gateway():
    register_adapter("fake", FakeAdapter)
    adapter = FakeAdapter()
    service = ReadQueryService(adapter, adapter.profile, Policy())
    set_gateway(DatabaseGateway(LocalClient(service), adapter.profile, Policy()))
    yield adapter
    set_gateway(None)


def _result(sql: str, **kwargs) -> ReportResult:
    return ReportResult(requirement=BusinessRequirement("Sales", "Monthly sales"),
                        plan=ExecutionPlan(objective="Sales"), sql=sql, **kwargs)


def test_requirement_model():
    requirement = BusinessRequirement("Sales", "Monthly sales", "prompt")
    assert requirement.description == "Monthly sales"


def test_execution_plan_defaults():
    assert ExecutionPlan(objective="Sales").chart_type == "table"


def test_report_result_hash_matches_contract_hash():
    assert _result("SELECT 1 ").sql_hash == sha256_text("SELECT 1")


def test_report_verification_requires_data_and_summary():
    from src.pipeline import ReportPipeline

    pipeline = object.__new__(ReportPipeline)
    empty = pipeline._verify_report_data({"title": "Sales", "summary": ""}, [])
    assert not empty["passed"]


def test_approve_sql_rejects_invalid_sql(fake_gateway):
    from src.pipeline import ReportPipeline

    with pytest.raises(ReportBoxError) as error:
        ReportPipeline().approve_sql(_result("DROP TABLE dim_customer"))
    assert error.value.code == "RB-SQL-003"
    assert fake_gateway.calls == []


def test_execute_requires_approval_and_unchanged_sql(fake_gateway):
    from src.pipeline import ReportPipeline

    pipeline = ReportPipeline()
    with pytest.raises(ReportBoxError) as error:
        pipeline.execute_approved(_result("SELECT segment FROM dim_customer"))
    assert error.value.code == "RB-APPROVAL-001"

    tampered = _result("SELECT segment FROM dim_customer", sql_approved=True, sql_approval_ref="APR-1")
    tampered.sql = "SELECT name FROM dim_customer"
    with pytest.raises(ReportBoxError) as error:
        pipeline.execute_approved(tampered)
    assert error.value.code == "RB-APPROVAL-002"
    assert fake_gateway.calls == []


def test_export_requires_final_approval():
    from src.report import export_csv

    result = _result("SELECT 1", sql_approved=True, verification={"passed": True})
    with pytest.raises(RuntimeError):
        export_csv(result, Path("exports/test"))
