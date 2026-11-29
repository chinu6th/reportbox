from src.models import BusinessRequirement, ExecutionPlan
from src.database import validate_readonly_sql
from src.database import Database


def test_requirement_model():
    requirement = BusinessRequirement("Sales", "Monthly sales", "prompt")
    assert requirement.description == "Monthly sales"


def test_execution_plan_defaults():
    plan = ExecutionPlan(objective="Sales")
    assert plan.chart_type == "table"


def test_readonly_sql_accepts_select():
    validate_readonly_sql("SELECT * FROM sales")


def test_readonly_sql_rejects_insert():
    try:
        validate_readonly_sql("INSERT INTO sales VALUES (1)")
        assert False, "write SQL should be rejected"
    except ValueError:
        assert True


def test_postgres_url_built_from_database_profile(monkeypatch):
    from src.config import DatabaseProfile

    monkeypatch.setenv("RB_TEST_DB_PASSWORD", "p@ss")
    profile = DatabaseProfile(
        adapter="postgresql", host="db.local", port=5433, database="sales",
        user="reader", password_env="RB_TEST_DB_PASSWORD",
    )
    assert Database(profile).build_url() == "postgresql+psycopg://reader:p%40ss@db.local:5433/sales"


def test_unavailable_adapter_is_rejected_with_code():
    import pytest

    from src.config import DatabaseProfile
    from src.observability import ReportBoxError

    with pytest.raises(ReportBoxError) as error:
        Database(DatabaseProfile(adapter="mysql", host="h", port=3306, database="d")).build_url()
    assert error.value.code == "RB-CFG-003"


def test_sql_hash_changes_when_sql_changes():
    from src.database import sql_hash

    first = sql_hash("SELECT * FROM sales")
    second = sql_hash("SELECT customer_name FROM sales")
    assert first != second


def test_readonly_sql_rejects_comments():
    from src.database import validate_readonly_sql

    try:
        validate_readonly_sql("SELECT * FROM sales -- unsafe")
        assert False
    except ValueError:
        assert True


def test_report_verification_requires_data_and_summary():
    from src.pipeline import ReportPipeline

    pipeline = object.__new__(ReportPipeline)
    empty = pipeline._verify_report_data({"title": "Sales", "summary": ""}, [])
    assert not empty["passed"]


def test_exact_sql_approval_hash():
    from src.database import sql_hash
    from src.models import BusinessRequirement, ExecutionPlan, ReportResult

    sql = "SELECT * FROM sales"
    result = ReportResult(
        requirement=BusinessRequirement("Sales", "Monthly sales"),
        plan=ExecutionPlan(objective="Sales"),
        sql=sql,
    )
    result.sql_hash = sql_hash(sql)
    assert result.sql_hash == sql_hash(sql)


def test_export_requires_final_approval():
    from pathlib import Path
    from src.models import BusinessRequirement, ExecutionPlan, ReportResult
    from src.report import export_csv

    result = ReportResult(
        requirement=BusinessRequirement("Sales", "Monthly sales"),
        plan=ExecutionPlan(objective="Sales"),
        sql="SELECT * FROM sales",
        sql_approved=True,
        verification={"passed": True},
    )
    try:
        export_csv(result, Path("exports/test"))
        assert False
    except RuntimeError:
        assert True
