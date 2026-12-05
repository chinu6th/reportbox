"""Deterministic SQL validator (planner §10)."""
import pytest

from src.contracts import sha256_text
from src.safety import Policy, validate_sql
from tests.fakes import pb_catalog

POLICY = Policy(version="test-1", pii_columns=["dim_customer.name"])
GOOD = (
    "SELECT c.segment, SUM(f.aum_value) AS aum FROM fact_portfolio f "
    "JOIN dim_customer c ON f.customer_id = c.customer_id GROUP BY c.segment"
)


def check(sql, policy=POLICY, max_rows=100):
    return validate_sql(sql, pb_catalog(), dialect="postgres", max_rows=max_rows, policy=policy)


def test_valid_query_passes_and_is_rewritten_safely():
    v = check(GOOD)
    assert v.passed, v.messages
    assert v.result.tables == ["public.dim_customer", "public.fact_portfolio"]
    assert "public.fact_portfolio.aum_value" in v.result.columns
    assert v.result.sql_hash == sha256_text(GOOD)
    assert v.result.policy_version == "test-1"
    assert "public.fact_portfolio" in v.executable_sql  # schema-qualified
    assert v.executable_sql.endswith("LIMIT 101")       # row cap + 1 to detect truncation


def test_small_existing_limit_is_kept_large_one_is_capped():
    assert check("SELECT segment FROM dim_customer LIMIT 10").executable_sql.endswith("LIMIT 10")
    assert check("SELECT segment FROM dim_customer LIMIT 100000").executable_sql.endswith("LIMIT 101")


@pytest.mark.parametrize("sql", [
    "SELECT segment FROM dim_customer UNION SELECT region FROM dim_relationship_manager",
    "WITH t AS (SELECT customer_id, aum_value FROM fact_portfolio) SELECT customer_id, aum_value FROM t",
    "SELECT d.year, SUM(f.revenue) FROM fact_portfolio f JOIN dim_date d USING (date_id) GROUP BY d.year",
    "SELECT * FROM dim_product",
])
def test_other_valid_shapes(sql):
    v = check(sql)
    assert v.passed, v.messages


def test_comments_are_removed():
    v = check("SELECT segment FROM dim_customer -- harmless note\n/* block */")
    assert v.passed and "--" not in v.executable_sql and "/*" not in v.executable_sql


def test_named_parameters_and_pii_are_reported():
    v = check("SELECT name FROM dim_customer WHERE segment = :seg")
    assert v.passed
    assert v.result.parameters == ["seg"]
    assert ":seg" in v.executable_sql
    assert v.result.pii_columns == ["public.dim_customer.name"]


@pytest.mark.parametrize("sql, code", [
    ("", "RB-SQL-001"),
    ("SELECT * FROM (", "RB-SQL-001"),
    ("SELECT 1; DROP TABLE dim_customer", "RB-SQL-002"),
    ("DROP TABLE dim_customer", "RB-SQL-003"),
    ("INSERT INTO dim_product (product_name) VALUES ('x')", "RB-SQL-003"),
    ("UPDATE dim_account SET status = 'Active'", "RB-SQL-003"),
    ("DELETE FROM dim_date", "RB-SQL-003"),
    ("COPY dim_customer TO '/tmp/x'", "RB-SQL-003"),
    ("SET search_path = other", "RB-SQL-003"),
    ("BEGIN", "RB-SQL-003"),
    ("CALL refresh_all()", "RB-SQL-003"),
    ("EXPLAIN ANALYZE SELECT 1", "RB-SQL-003"),
    ("VACUUM", "RB-SQL-003"),
    ("SELECT * INTO copy_t FROM dim_customer", "RB-SQL-004"),
    ("SELECT * FROM dim_customer FOR UPDATE", "RB-SQL-004"),
    ("WITH d AS (DELETE FROM dim_date RETURNING *) SELECT * FROM d", "RB-SQL-004"),
    ("SELECT * FROM dim_customer WHERE customer_id = $1", "RB-SQL-004"),
    ("SELECT pg_sleep(10)", "RB-SQL-005"),
    ("SELECT nextval('dim_customer_customer_id_seq')", "RB-SQL-005"),
    ("SELECT dblink('host=x', 'select 1')", "RB-SQL-005"),
    ("SELECT current_setting('data_directory')", "RB-SQL-005"),
    ("SELECT * FROM pgagent.pga_job", "RB-SQL-006"),
    ("SELECT * FROM pg_catalog.pg_authid", "RB-SQL-006"),
    ("SELECT * FROM information_schema.tables", "RB-SQL-006"),
    ("SELECT * FROM customers", "RB-SQL-006"),
    ("SELECT * FROM otherdb.public.dim_customer", "RB-SQL-006"),
    ("SELECT bogus FROM dim_customer", "RB-SQL-007"),
    ("SELECT customer_id FROM fact_portfolio f JOIN dim_customer c ON f.customer_id = c.customer_id", "RB-SQL-007"),
])
def test_rejections(sql, code):
    v = check(sql)
    assert not v.passed
    assert code in v.result.reason_codes, v.messages
    assert v.executable_sql is None
    assert all(message.startswith("RB-SQL-") for message in v.messages)


def test_policy_denied_column_blocks_explicit_and_star():
    policy = Policy(version="deny-1", denied_columns=["dim_customer.domicile"])
    assert "RB-SQL-008" in check("SELECT domicile FROM dim_customer", policy).result.reason_codes
    assert "RB-SQL-008" in check("SELECT * FROM dim_customer", policy).result.reason_codes
    assert check("SELECT segment FROM dim_customer", policy).passed


def test_policy_extra_denied_function():
    policy = Policy(version="f-1", denied_functions=["upper"])
    assert "RB-SQL-005" in check("SELECT upper(segment) FROM dim_customer", policy).result.reason_codes


BALANCE_POLICY = Policy(version="bal-1", balance_columns=["fact_portfolio.aum_value"],
                        snapshot_columns=["dim_date.full_date", "dim_date.date_id", "fact_portfolio.date_id"])


@pytest.mark.parametrize("sql", [
    # what the LLM produced in a live run: averages line items, not region totals
    "SELECT r.region, AVG(f.aum_value) AS a FROM public.fact_portfolio f JOIN public.dim_relationship_manager r "
    "ON r.rm_id = f.rm_id JOIN public.dim_date d ON d.date_id = f.date_id WHERE d.year = 2024 GROUP BY r.region",
    # also produced live: sums a year of month-end balances, then averages one number per region
    "WITH m AS (SELECT r.region, SUM(f.aum_value) AS aum FROM public.fact_portfolio f JOIN public.dim_relationship_manager r "
    "ON r.rm_id = f.rm_id JOIN public.dim_date d ON d.date_id = f.date_id WHERE d.year = 2024 GROUP BY r.region) "
    "SELECT region, AVG(aum) FROM m GROUP BY region",
    # raw balance rows passed through a CTE, then averaged outside it (seen in the evaluation)
    "WITH l AS (SELECT c.risk_profile, f.aum_value FROM public.fact_portfolio f JOIN public.dim_customer c "
    "ON c.customer_id = f.customer_id WHERE f.date_id = (SELECT MAX(date_id) FROM public.fact_portfolio)) "
    "SELECT risk_profile, AVG(aum_value) FROM l GROUP BY risk_profile",
    # plain sum over all dates
    "SELECT c.segment, SUM(f.aum_value) FROM public.fact_portfolio f JOIN public.dim_customer c "
    "ON c.customer_id = f.customer_id GROUP BY c.segment",
])
def test_balance_misuse_is_rejected(sql):
    v = check(sql, BALANCE_POLICY)
    assert "RB-SQL-009" in v.result.reason_codes, v.messages


@pytest.mark.parametrize("sql", [
    "SELECT c.segment, SUM(f.aum_value) FROM public.fact_portfolio f JOIN public.dim_customer c ON c.customer_id = f.customer_id "
    "JOIN public.dim_date d ON d.date_id = f.date_id WHERE d.full_date = DATE '2024-12-31' GROUP BY c.segment",
    "WITH latest AS (SELECT MAX(d.full_date) AS as_of FROM public.dim_date d) SELECT SUM(f.aum_value) "
    "FROM public.fact_portfolio f JOIN public.dim_date d ON d.date_id = f.date_id JOIN latest l ON d.full_date = l.as_of",
    "WITH m AS (SELECT r.region, d.full_date, SUM(f.aum_value) AS aum FROM public.fact_portfolio f "
    "JOIN public.dim_relationship_manager r ON r.rm_id = f.rm_id JOIN public.dim_date d ON d.date_id = f.date_id "
    "GROUP BY r.region, d.full_date) SELECT region, AVG(aum) FROM m GROUP BY region",
    "SELECT d.full_date, SUM(f.aum_value) FROM public.fact_portfolio f JOIN public.dim_date d ON d.date_id = f.date_id "
    "GROUP BY d.full_date",
    "SELECT SUM(f.revenue) FROM public.fact_portfolio f",  # flows may be summed freely
])
def test_correct_balance_patterns_pass(sql):
    v = check(sql, BALANCE_POLICY)
    assert v.passed, v.messages


@pytest.mark.parametrize("sql, expected", [
    ("SELECT name, segment FROM dim_customer", ["name"]),
    ("SELECT * FROM dim_customer", ["name"]),
    ("WITH t AS (SELECT c.name AS who, SUM(f.revenue) AS rev FROM fact_portfolio f JOIN dim_customer c "
     "ON c.customer_id = f.customer_id GROUP BY c.name) SELECT who AS client, rev FROM t", ["client"]),
    ("SELECT UPPER(c.name) || '!' AS shout FROM dim_customer c", ["shout"]),
    ("SELECT segment, COUNT(*) AS n FROM dim_customer GROUP BY segment", []),
])
def test_result_columns_derived_from_pii_are_reported(sql, expected):
    v = check(sql)
    assert v.passed, v.messages
    assert v.result.pii_output_columns == expected
