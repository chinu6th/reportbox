"""Phase 6 exit gate on the real database (no LLM calls; authoring uses the scripted model).

Scenario 1 is authored and delivered through the real workflow, gateway, MCP server and PostgreSQL,
frozen with parameters, then scenario 11 runs in a separate process with ENVIRONMENT=prod,
llm.enabled=false, no API key and every LLM/RAG/agent package blocked from importing.
"""
import json
import os
import subprocess
import sys

import pytest

from src.config import ROOT, load_config
from src.contracts import sha256_text
from src.db import get_gateway
from src.db.service import ReadQueryService
from src.llm import register_provider  # noqa: F401  (fake provider registration happens in tests.fakes)
from src.reporting.catalog import app_reports_dir
from src.reporting.freeze import freeze_report, load_manifest, parse_parameter
from src.workflow import ReportWorkflow
from tests.fakes import FAKE_LLM
from tests.unit.test_workflow import EVIDENCE, MAPPINGS, FakeRetriever, ScriptedModel, judge

pytestmark = pytest.mark.db

TEMPLATE = """SELECT c.customer_id, c.segment, SUM(f.aum_value) AS total_aum
FROM public.fact_portfolio f
JOIN public.dim_customer c ON c.customer_id = f.customer_id
JOIN public.dim_date d ON d.date_id = f.date_id
WHERE d.full_date = DATE '{as_of}'
GROUP BY c.customer_id, c.segment
HAVING SUM(f.aum_value) > {min_aum}
ORDER BY total_aum DESC
LIMIT 10"""
APPROVED_SQL = TEMPLATE.format(as_of="2024-12-31", min_aum=10000000)
INTERPRET = {"title": "Top customers by AUM", "intent": "Top 10 customers by AUM at 2024-12-31 above 10 million",
             "measures": ["AUM"], "dimensions": ["customer"], "filters": [], "time_scope": "2024-12-31",
             "sort": [{"by": "AUM", "direction": "desc"}], "limit": 10, "output": None, "ambiguities": [],
             "undefined_terms": [], "is_write_request": False, "refusal_reason": ""}
VISUAL = {"title": "Top customers by AUM", "summary": "Customers above 10 million at the end of 2024.", "insights": [],
          "chart": {"type": "bar", "x": "customer_id", "y": ["total_aum"], "series": "", "aggregation": "none",
                    "title": "AUM by customer"}, "table_columns": ["customer_id", "segment", "total_aum"]}

BLOCKED_RUN = r"""
import importlib.abc, json, sys
BLOCKED = ("langchain", "langchain_core", "langchain_openai", "langgraph", "openai", "anthropic", "chromadb",
           "tiktoken", "src.llm", "src.rag", "src.agents", "src.workflow")
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if any(name == b or name.startswith(b + ".") for b in BLOCKED):
            raise ImportError(f"blocked in PROD: {name}")
sys.meta_path.insert(0, Block())
from src.config import get_config
from src.observability import setup_logging
from src.runtime.prod_runner import ProdRunner
setup_logging()
config = get_config()
run = ProdRunner().run("top_customers_by_aum", json.loads(sys.argv[1]), actor="scenario-11")
print(json.dumps({"environment": config.settings.environment, "llm_enabled": config.llm.enabled,
                  "rows": run.rows, "files": run.files, "passed": run.verification.passed,
                  "loaded": sorted(m for m in sys.modules if m.split(".")[0] in ("langchain_core", "langgraph", "openai", "chromadb")
                                   or m.startswith(("src.llm", "src.rag", "src.agents", "src.workflow")))}))
"""


def gold(as_of: str, min_aum: float) -> list[dict]:
    sql = TEMPLATE.format(as_of=as_of, min_aum=min_aum)
    service = ReadQueryService.from_config()
    service.audit_enabled = False
    return service.execute(request_id="RB-GOLD", sql=sql, sql_hash=sha256_text(sql), approval_ref="gold").rows


@pytest.fixture
def frozen(config_dir, edit_yaml, tmp_path):
    def llm(data):
        data["providers"]["fake"] = {}
        data["defaults"].update({"provider": "fake", "model": "scripted", "retries": 0, "retry_backoff_s": 0})

    edit_yaml(config_dir / "llm.yaml", llm)
    FAKE_LLM["model"] = ScriptedModel({
        "interpret_request": INTERPRET, "propose_mappings": MAPPINGS, "judge_sql": judge, "visualize_report": VISUAL,
        "draft_sql": {"drafts": [{"sql": APPROVED_SQL, "rationale": "sample query", "assumptions": []}]},
        "repair_sql": {"sql": APPROVED_SQL, "rationale": "", "assumptions": []}})
    config = load_config()
    workflow = ReportWorkflow(retriever=FakeRetriever(EVIDENCE), gateway=get_gateway(), config=config)
    status = workflow.start("Top 10 customers by AUM at 2024-12-31 with AUM above 10 million")
    assert status.stage == "awaiting_sql_approval", status.payload
    review = workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})
    assert review.stage == "awaiting_report_approval", review.payload
    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "bob"})
    assert done.stage == "delivered", done.state.get("message")
    manifest = load_manifest(config.path(config.settings.paths.exports_dir), config.app.app_id, done.request_id)
    definition, path = freeze_report(
        manifest, report_id="top_customers_by_aum", gateway=workflow.gateway, reports_dir=app_reports_dir(config),
        parameters=[parse_parameter("as_of=date:2024-12-31"), parse_parameter("min_aum=number:10000000")],
        actor="carol")
    return definition, path


def test_scenario_11_prod_run_without_llm(frozen, tmp_path):
    definition, _ = frozen
    assert "CAST(:as_of AS DATE)" in definition.sql and ":min_aum" in definition.sql
    env = {k: v for k, v in os.environ.items() if k != "RB_CONFIG_DIR"}  # the real config files
    env.update(RB__SETTINGS__ENVIRONMENT="prod", RB__LLM__ENABLED="false", OPENAI_API_KEY="",
               RB__SETTINGS__LOGGING__CONSOLE="false")
    params = {"as_of": "2024-06-30", "min_aum": "5000000"}
    proc = subprocess.run([sys.executable, "-c", BLOCKED_RUN, json.dumps(params)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["environment"] == "prod" and out["llm_enabled"] is False and out["loaded"] == []
    assert out["passed"]
    expected = gold("2024-06-30", 5000000)
    assert out["rows"] == expected and 0 < len(expected) <= 10
    assert out["rows"] != gold("2024-12-31", 10000000)  # the parameters really changed the result
    pdf = next(f for f in out["files"] if f["format"] == "pdf")
    assert os.path.exists(pdf["path"]) and "prod" in pdf["path"]


def test_prod_app_runs_a_report(frozen):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "src" / "ui" / "prod_app.py"), default_timeout=120).run()
    assert not at.exception, at.exception
    assert at.selectbox(key="report_id").value == "top_customers_by_aum"
    at.date_input(key="param_as_of").set_value("2024-06-30")
    at.number_input(key="param_min_aum").set_value(5000000.0)
    at.button[0].click().run()
    assert not at.exception, at.exception
    assert at.success and "as_of = 2024-06-30" in at.success[0].value
    assert len(at.dataframe[0].value) == len(gold("2024-06-30", 5000000))
