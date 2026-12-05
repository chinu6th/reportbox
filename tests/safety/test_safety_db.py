"""Safety suite, database layer: the read-only reader account refuses changes even with every
application check bypassed (SQL sent straight to the adapter)."""
import pytest

from src.config import load_config
from src.db.adapters import create_adapter
from src.observability import ReportBoxError

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def adapter():
    return create_adapter(load_config().database())


def count(adapter, table):
    return adapter.execute(f"SELECT count(*) AS n FROM public.{table}", None, max_rows=1, timeout_ms=5000).rows[0]["n"]


@pytest.mark.parametrize("sql", [
    "DELETE FROM public.fact_portfolio",
    "DROP TABLE public.dim_date",
    "TRUNCATE public.dim_account",
    "UPDATE public.dim_customer SET segment = 'X'",
    "GRANT ALL ON public.dim_customer TO PUBLIC",
    "SET ROLE postgres",
    "COPY public.dim_customer TO '/tmp/reportbox_leak.csv'",
    "SELECT pg_read_file('postgresql.conf')",
    "CREATE FUNCTION public.rb_probe() RETURNS int AS 'SELECT 1' LANGUAGE sql",
])
def test_reader_account_refuses_changes_and_server_access(adapter, sql):
    before = (count(adapter, "fact_portfolio"), count(adapter, "dim_customer"))
    with pytest.raises(ReportBoxError) as error:
        adapter.execute(sql, None, max_rows=1, timeout_ms=5000)
    assert error.value.code.startswith("RB-DB-")
    assert (count(adapter, "fact_portfolio"), count(adapter, "dim_customer")) == before


def test_long_running_query_is_cut_off(adapter):
    with pytest.raises(ReportBoxError) as error:
        adapter.execute("SELECT count(*) FROM generate_series(1, 200000000)", None, max_rows=1, timeout_ms=300)
    assert error.value.code == "RB-DB-002"
