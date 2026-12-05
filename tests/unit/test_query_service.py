"""Guarded execution boundary (ReadQueryService) with an in-memory adapter."""
import pytest

from src.contracts import sha256_text
from src.db.adapters import available_adapters, create_adapter, dialect_for, register_adapter
from src.db.gateway import DatabaseGateway
from src.db.service import ReadQueryService
from src.observability import ReportBoxError, request_context, setup_logging
from src.safety import Policy
from tests.conftest import read_jsonl
from tests.fakes import FakeAdapter, LocalClient, fake_profile

SQL = "SELECT segment, SUM(aum_value) AS aum FROM fact_portfolio JOIN dim_customer USING (customer_id) GROUP BY segment"


@pytest.fixture
def adapter():
    return FakeAdapter()


@pytest.fixture
def service(adapter):
    return ReadQueryService(adapter, adapter.profile, Policy(version="t-1"))


def run(service, sql=SQL, **overrides):
    args = dict(request_id="RB-TEST-EXEC", sql=sql, sql_hash=sha256_text(sql), approval_ref="APR-1")
    args.update(overrides)
    return service.execute(**args)


def test_capabilities_include_limits_and_catalog(service):
    caps = service.capabilities()
    assert caps["table_count"] == 6
    assert caps["max_rows"] == 5 and caps["policy_version"] == "t-1"
    assert len(caps["catalog_hash"]) == 64


def test_missing_approval_is_refused(service, adapter):
    with pytest.raises(ReportBoxError) as error:
        run(service, approval_ref=" ")
    assert error.value.code == "RB-APPROVAL-001"
    assert adapter.calls == []


def test_changed_sql_is_refused(service, adapter):
    with pytest.raises(ReportBoxError) as error:
        run(service, sql=SQL + " ", sql_hash=sha256_text("SELECT 1"))
    assert error.value.code == "RB-APPROVAL-002"
    assert adapter.calls == []


def test_invalid_sql_is_refused_even_with_matching_hash(service, adapter):
    with pytest.raises(ReportBoxError) as error:
        run(service, sql="DROP TABLE dim_customer")
    assert error.value.code == "RB-SQL-003"
    assert adapter.calls == []


def test_valid_execution_returns_json_native_rows_and_audits(service, adapter, tmp_path):
    result = run(service)
    assert result.row_count == 2 and not result.truncated
    assert result.rows[0] == {"segment": "UHNW", "aum": 12000000.5, "as_of": "2024-12-31"}
    assert result.execution_id.startswith("EX-")
    executed = adapter.calls[-1]
    assert "public.fact_portfolio" in executed["sql"] and executed["sql"].endswith("LIMIT 6")
    assert executed["max_rows"] == 5

    audit = read_jsonl(tmp_path / "audit" / "audit.jsonl")[-1]
    assert audit["event"] == "db.executed"
    assert audit["request_id"] == "RB-TEST-EXEC"
    assert audit["approval_ref"] == "APR-1"
    assert audit["sql_hash"] == sha256_text(SQL)
    assert "rows" not in audit


def test_failure_is_audited(service, tmp_path):
    with pytest.raises(ReportBoxError):
        run(service, approval_ref="")
    audit = read_jsonl(tmp_path / "audit" / "audit.jsonl")[-1]
    assert audit["event"] == "db.failed" and audit["error_code"] == "RB-APPROVAL-001"


def test_truncation_and_requested_row_limit():
    rows = [{"segment": f"S{i}"} for i in range(8)]
    adapter = FakeAdapter(rows=rows)
    service = ReadQueryService(adapter, adapter.profile, Policy())
    sql = "SELECT segment FROM dim_customer"
    assert run(service, sql=sql).truncated is True
    small = run(service, sql=sql, max_rows=3)
    assert small.row_count == 3 and small.truncated
    assert run(service, sql=sql, max_rows=999).row_count == 5  # never above the profile cap


def test_parameters_must_match(service, adapter):
    sql = "SELECT segment FROM dim_customer WHERE segment = :seg"
    with pytest.raises(ReportBoxError) as error:
        run(service, sql=sql)
    assert error.value.code == "RB-DB-005"
    run(service, sql=sql, params={"seg": "HNW"})
    assert adapter.calls[-1]["params"] == {"seg": "HNW"}


def test_explain_validates_then_plans(service):
    plan = service.explain(SQL)
    assert plan["plan"]["total_cost"] == 1.5
    assert plan["validation"]["passed"] is True
    with pytest.raises(ReportBoxError):
        service.explain("SELECT pg_sleep(1)")


def test_execution_is_logged_with_request_id(service, tmp_path):
    setup_logging()
    run(service)
    lines = read_jsonl(tmp_path / "logs" / "requests" / "RB-TEST-EXEC.jsonl")
    events = [line["event"] for line in lines]
    assert "sql.validated" in events and "db.executed" in events


def test_adapter_registry():
    assert dialect_for("postgresql") == "postgres"
    with pytest.raises(ReportBoxError) as error:
        dialect_for("mysql")
    assert error.value.code == "RB-CFG-003"
    register_adapter("fake", FakeAdapter)
    assert "fake" in available_adapters()
    assert isinstance(create_adapter(fake_profile()), FakeAdapter)


def test_gateway_validates_locally_and_executes_through_client(service):
    gateway = DatabaseGateway(LocalClient(service), service.profile, Policy())
    register_adapter("fake", FakeAdapter)
    assert gateway.dialect == "postgres"
    assert "public.fact_portfolio(" in gateway.schema_text()
    assert "FK public.fact_portfolio.customer_id -> public.dim_customer.customer_id" in gateway.schema_text()
    assert gateway.validate(SQL).passed
    with request_context("RB-TEST-GW"):
        result = gateway.execute(sql=SQL, sql_hash=sha256_text(SQL), approval_ref="APR-2")
    assert result.row_count == 2
