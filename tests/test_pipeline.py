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


def test_sqlite_database_url():
    import src.database as database_module

    original_url = database_module.DB_URL
    original_dialect = database_module.DB_DIALECT
    original_database = database_module.DB_CONFIG["database"]
    try:
        database_module.DB_URL = ""
        database_module.DB_DIALECT = "sqlite"
        database_module.DB_CONFIG["database"] = "reportbox.db"
        assert Database().build_url() == "sqlite:///reportbox.db"
    finally:
        database_module.DB_URL = original_url
        database_module.DB_DIALECT = original_dialect
        database_module.DB_CONFIG["database"] = original_database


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
