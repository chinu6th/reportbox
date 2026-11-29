"""End-to-end through the real MCP server process (stdio) and PostgreSQL.

Run with: pytest -m db
"""
import sys

import pytest

from src.config import ROOT, child_process_env, get_config
from src.contracts import sha256_text
from src.db.mcp_client import McpDatabaseClient
from src.observability import ReportBoxError
from tests.conftest import read_jsonl

pytestmark = pytest.mark.db

TOP_SQL = (
    "SELECT c.segment, SUM(f.aum_value) AS aum FROM fact_portfolio f "
    "JOIN dim_customer c ON c.customer_id = f.customer_id JOIN dim_date d ON d.date_id = f.date_id "
    "WHERE d.full_date = DATE '2024-12-31' GROUP BY c.segment ORDER BY aum DESC"
)


@pytest.fixture
def client():
    mcp = McpDatabaseClient([sys.executable, "-m", "src.mcp_server.server"], cwd=str(ROOT),
                            env=child_process_env(), call_timeout_s=get_config().settings.mcp.call_timeout_s)
    yield mcp
    mcp.close()


def test_capabilities_catalog_explain_and_execute(client, tmp_path):
    caps = client.capabilities()
    assert caps["adapter"] == "postgresql" and caps["table_count"] == 6
    assert caps["policy_version"] == "pb-policy-1"
    assert len(client.catalog().tables) == 6
    assert client.explain(TOP_SQL)["plan"]["total_cost"] > 0

    result = client.execute(request_id="RB-TEST-MCP", sql=TOP_SQL, sql_hash=sha256_text(TOP_SQL),
                            approval_ref="APR-MCP-1")
    assert result.columns == ["segment", "aum"]
    assert {row["segment"] for row in result.rows} == {"Retail", "HNW", "UHNW"}

    # The server process logged and audited into the same (test) folders, keyed by request id.
    server_lines = read_jsonl(tmp_path / "logs" / "requests" / "RB-TEST-MCP.jsonl")
    assert "db.executed" in {line["event"] for line in server_lines}
    audit = [r for r in read_jsonl(tmp_path / "audit" / "audit.jsonl") if r["request_id"] == "RB-TEST-MCP"]
    assert audit and audit[-1]["approval_ref"] == "APR-MCP-1" and audit[-1]["actor"] == "mcp_server"


def test_server_refuses_unsafe_or_unapproved_requests(client):
    with pytest.raises(ReportBoxError) as error:
        client.execute(request_id="RB-TEST-MCP2", sql=TOP_SQL, sql_hash=sha256_text("SELECT 1"), approval_ref="A")
    assert error.value.code == "RB-APPROVAL-002"

    drop = "DROP TABLE dim_customer"
    with pytest.raises(ReportBoxError) as error:
        client.execute(request_id="RB-TEST-MCP2", sql=drop, sql_hash=sha256_text(drop), approval_ref="A")
    assert error.value.code == "RB-SQL-003"

    with pytest.raises(ReportBoxError) as error:
        client.execute(request_id="RB-TEST-MCP2", sql=TOP_SQL, sql_hash=sha256_text(TOP_SQL), approval_ref="")
    assert error.value.code == "RB-APPROVAL-001"
