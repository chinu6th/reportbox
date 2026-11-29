"""PostgreSQL adapter contract tests against the real database, as the app's read-only login.

Template for future adapters: the same checks must pass for every supported database.
Run with: pytest -m db
"""
import pytest

from src.config import get_config
from src.contracts import sha256_text
from src.db.adapters import create_adapter
from src.db.service import ReadQueryService
from src.observability import ReportBoxError
from src.safety import load_policy

pytestmark = pytest.mark.db

EXPECTED_TABLES = {
    "public.dim_account", "public.dim_customer", "public.dim_date",
    "public.dim_product", "public.dim_relationship_manager", "public.fact_portfolio",
}


@pytest.fixture(scope="module")
def adapter():
    return create_adapter(get_config().database())


def test_app_uses_read_only_identity(adapter):
    assert adapter.profile.user == "reportbox_reader"
    caps = adapter.capabilities()
    assert caps.adapter == "postgresql" and caps.server_version.startswith("18")


def test_catalog_shows_only_granted_tables_and_keys(adapter):
    catalog = adapter.introspect()
    assert {f"{t.schema_name}.{t.name}" for t in catalog.tables} == EXPECTED_TABLES
    assert all(t.primary_key for t in catalog.tables)
    assert {(fk.column, fk.ref_table) for fk in catalog.foreign_keys} == {
        ("customer_id", "dim_customer"), ("account_id", "dim_account"), ("product_id", "dim_product"),
        ("date_id", "dim_date"), ("rm_id", "dim_relationship_manager"),
    }


def test_execute_reads_rows_and_detects_truncation(adapter):
    result = adapter.execute("SELECT customer_id FROM public.dim_customer ORDER BY customer_id", None,
                             max_rows=5, timeout_ms=10_000)
    assert result.columns == ["customer_id"]
    assert len(result.rows) == 5 and result.truncated
    every_fact_joins = adapter.execute(
        "SELECT count(*) AS n FROM public.fact_portfolio f "
        "JOIN public.dim_customer USING (customer_id) JOIN public.dim_account USING (account_id) "
        "JOIN public.dim_product USING (product_id) JOIN public.dim_date USING (date_id) "
        "JOIN public.dim_relationship_manager USING (rm_id)", None, max_rows=1, timeout_ms=10_000)
    total = adapter.execute("SELECT count(*) AS n FROM public.fact_portfolio", None, max_rows=1, timeout_ms=10_000)
    assert every_fact_joins.rows == total.rows and total.rows[0]["n"] > 2000


def test_named_parameters_and_literal_percent(adapter):
    result = adapter.execute(
        "SELECT count(*) AS n FROM public.dim_customer WHERE segment = :seg AND name LIKE 'A%'",
        {"seg": "HNW"}, max_rows=1, timeout_ms=10_000,
    )
    assert result.rows[0]["n"] >= 0
    with pytest.raises(ReportBoxError) as error:
        adapter.execute("SELECT 1 WHERE 1 = :x", None, max_rows=1, timeout_ms=1000)
    assert error.value.code == "RB-DB-005"


def test_timeout_is_enforced(adapter):
    with pytest.raises(ReportBoxError) as error:
        adapter.execute("SELECT pg_sleep(3)", None, max_rows=1, timeout_ms=300)
    assert error.value.code == "RB-DB-002"


@pytest.mark.parametrize("sql", [
    "INSERT INTO public.dim_product (product_name) VALUES ('x')",
    "UPDATE public.dim_account SET status = 'Active'",
    "CREATE TABLE public.reportbox_probe (i int)",
    "SELECT * FROM pgagent.pga_job",
    "SELECT * FROM pg_catalog.pg_authid",
])
def test_database_refuses_writes_and_other_objects_even_without_validator(adapter, sql):
    with pytest.raises(ReportBoxError) as error:
        adapter.execute(sql, None, max_rows=1, timeout_ms=5000)
    assert error.value.code == "RB-DB-003"


def test_explain_does_not_execute(adapter):
    plan = adapter.explain("SELECT * FROM public.fact_portfolio WHERE aum_value > :m", {"m": 1})
    assert plan.total_cost and plan.total_cost > 0


def test_service_end_to_end_on_real_data():
    service = ReadQueryService.from_config()
    sql = (
        "SELECT c.customer_id, SUM(f.aum_value) AS aum FROM fact_portfolio f "
        "JOIN dim_customer c ON c.customer_id = f.customer_id JOIN dim_date d ON d.date_id = f.date_id "
        "WHERE d.full_date = DATE '2024-12-31' GROUP BY c.customer_id HAVING SUM(f.aum_value) > 10000000 "
        "ORDER BY aum DESC LIMIT 10"
    )
    result = service.execute(request_id="RB-TEST-PG", sql=sql, sql_hash=sha256_text(sql), approval_ref="APR-T")
    assert result.row_count == 10
    assert isinstance(result.rows[0]["aum"], float) and result.rows[0]["aum"] > 10_000_000
    assert service.policy.version == load_policy().version == "pb-policy-3"
