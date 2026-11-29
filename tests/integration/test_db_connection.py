"""Phase 0 exit gate: the application can reach the PostgreSQL sample database.

Run with: pytest -m db
"""
import pytest

pytestmark = pytest.mark.db

EXPECTED_TABLES = {
    "dim_account",
    "dim_customer",
    "dim_date",
    "dim_product",
    "dim_relationship_manager",
    "fact_portfolio",
}


def test_app_database_reaches_star_schema():
    from src.database import Database

    schema = Database().schema()
    tables = {line.split(":", 1)[0] for line in schema.splitlines()}
    assert EXPECTED_TABLES <= tables


def test_fact_rows_join_to_every_dimension():
    from sqlalchemy import text

    from src.database import Database

    sql = text(
        """
        SELECT count(*)
        FROM fact_portfolio f
        JOIN dim_customer c USING (customer_id)
        JOIN dim_account a USING (account_id)
        JOIN dim_product p USING (product_id)
        JOIN dim_date d USING (date_id)
        JOIN dim_relationship_manager r USING (rm_id)
        """
    )
    with Database().connect().connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        joined = connection.execute(sql).scalar_one()
        total = connection.execute(text("SELECT count(*) FROM fact_portfolio")).scalar_one()
    assert total > 0
    assert joined == total
