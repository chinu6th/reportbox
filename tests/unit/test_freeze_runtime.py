"""Phase 6: freezing approved reports and the PROD runtime (offline: scripted LLM, in-memory database)."""
import json
from pathlib import Path

import pytest
import yaml

from src.config import load_config
from src.contracts import ParameterSpec
from src.observability import ReportBoxError
from src.reporting.catalog import activate, app_reports_dir, definition_path, list_reports, load_definition
from src.reporting.freeze import freeze_report, load_manifest, parameterize, parse_parameter
from src.runtime.prod_runner import ProdRunner, coerce_parameters
from tests.conftest import read_jsonl
from tests.unit.test_workflow import env  # noqa: F401  (fixture)

LITERAL_SQL = ("SELECT c.segment, SUM(f.aum_value) AS aum FROM public.fact_portfolio f "
               "JOIN public.dim_customer c ON c.customer_id = f.customer_id "
               "JOIN public.dim_date d ON d.date_id = f.date_id WHERE d.full_date = DATE '2024-12-31' "
               "GROUP BY c.segment HAVING SUM(f.aum_value) > 1000000 ORDER BY aum DESC LIMIT 10")
PARAMS = [ParameterSpec(name="as_of", type="date", default="2024-12-31"),
          ParameterSpec(name="min_aum", type="number", default=1000000.0)]


# --------------------------------------------------------------------------- parameters
def test_parse_parameter():
    assert parse_parameter("as_of=date:2024-12-31").default == "2024-12-31"
    assert parse_parameter("min_aum=number:1e6").default == 1000000.0
    assert parse_parameter("n=integer:5").default == 5
    for bad in ("as_of", "x=money:1", "d=date:31/12/2024"):
        with pytest.raises(ReportBoxError) as error:
            parse_parameter(bad)
        assert error.value.code == "RB-FREEZE-002"


def test_parameterize_replaces_exactly_one_literal():
    sql = parameterize(LITERAL_SQL, "postgres", PARAMS)
    assert "CAST(:as_of AS DATE)" in sql and "> :min_aum" in sql and "LIMIT 10" in sql
    assert "2024-12-31" not in sql and "1000000" not in sql
    bare = parameterize("SELECT 1 FROM public.dim_date d WHERE d.full_date = '2024-12-31'", "postgres", PARAMS[:1])
    assert "CAST(:as_of AS DATE)" in bare


@pytest.mark.parametrize("sql, spec, reason", [
    (LITERAL_SQL, ParameterSpec(name="x", type="number", default=42), "appears 0 time"),
    ("SELECT 1 FROM t WHERE a = 5 OR b = 5", ParameterSpec(name="x", type="integer", default=5), "appears 2 time"),
    (LITERAL_SQL, ParameterSpec(name="top", type="integer", default=10), "LIMIT"),
])
def test_parameterize_refuses_ambiguous_or_limit(sql, spec, reason):
    with pytest.raises(ReportBoxError) as error:
        parameterize(sql, "postgres", [spec])
    assert error.value.code == "RB-FREEZE-002" and reason in error.value.message


# --------------------------------------------------------------------------- end to end: author -> freeze -> PROD
@pytest.fixture
def delivered(env):  # noqa: F811
    """A report authored by the (scripted) workflow, approved twice and delivered."""
    workflow, model, adapter = env({"draft_sql": {"drafts": [{"sql": LITERAL_SQL, "rationale": "r", "assumptions": []}]}})
    status = workflow.start("AUM by segment as of 2024-12-31 above 1 million")
    status = workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})
    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "bob"})
    assert done.stage == "delivered", done.state.get("message")
    config = workflow.config
    manifest = load_manifest(config.path(config.settings.paths.exports_dir), config.app.app_id, done.request_id)
    return workflow, adapter, manifest


def freeze(workflow, manifest, **kwargs):
    config = workflow.config
    return freeze_report(manifest, report_id="aum_by_segment", parameters=kwargs.pop("parameters", PARAMS),
                         gateway=workflow.gateway, reports_dir=app_reports_dir(config), actor="carol", **kwargs)


def test_freeze_writes_an_immutable_versioned_definition(delivered, tmp_path):
    workflow, adapter, manifest = delivered
    definition, path = freeze(workflow, manifest)
    assert path == tmp_path / "reports" / "private_banking" / "aum_by_segment" / "1.0.0" / "definition.yaml"
    assert definition.version == "1.0.0" and definition.approved_sql_hash == manifest["sql_hash"]
    assert ":as_of" in definition.sql and definition.sql_hash != manifest["sql_hash"]
    assert [a.kind for a in definition.approvals if a.decision == "approve"] == ["sql", "report"]
    assert definition.data_fingerprint == manifest["rows_hash"] and definition.frozen_by == "carol"
    assert adapter.calls[-1]["params"] == {"as_of": "2024-12-31", "min_aum": 1000000.0}  # equivalence run
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert stored["report_id"] == "aum_by_segment" and stored["parameters"][0]["name"] == "as_of"

    second, _ = freeze(workflow, manifest)
    assert second.version == "2.0.0"
    assert list_reports(app_reports_dir(workflow.config))[0]["active"] == "2.0.0"
    assert activate(app_reports_dir(workflow.config), "aum_by_segment", "1.0.0") == "2.0.0"  # rollback
    assert load_definition(app_reports_dir(workflow.config), "aum_by_segment").version == "1.0.0"
    audit = [r["event"] for r in read_jsonl(tmp_path / "audit" / "audit.jsonl")]
    assert audit.count("report.frozen") == 2


def test_freeze_refuses_unapproved_or_non_equivalent(delivered):
    workflow, adapter, manifest = delivered
    tampered = dict(manifest, report_hash="0" * 64)
    with pytest.raises(ReportBoxError) as error:
        freeze(workflow, tampered)
    assert error.value.code == "RB-FREEZE-001"
    unverified = dict(manifest, verification_passed=False)
    with pytest.raises(ReportBoxError) as error:
        freeze(workflow, unverified)
    assert error.value.code == "RB-FREEZE-001"
    adapter.rows = [dict(r, aum=r["aum"] + 1) for r in adapter.rows]  # data no longer reproduces the approval
    with pytest.raises(ReportBoxError) as error:
        freeze(workflow, manifest)
    assert error.value.code == "RB-FREEZE-003"
    assert not list_reports(app_reports_dir(workflow.config))


def test_prod_run_with_parameters_delivers_without_llm(delivered, tmp_path):
    workflow, adapter, manifest = delivered
    freeze(workflow, manifest)
    runner = ProdRunner(gateway=workflow.gateway, config=load_config())
    run = runner.run("aum_by_segment", {"as_of": "2024-06-30", "min_aum": "5000000"}, actor="dave")
    assert adapter.calls[-1]["op"] == "execute"
    assert adapter.calls[-1]["params"] == {"as_of": "2024-06-30", "min_aum": 5000000.0}
    assert run.verification.passed and run.verification.checks[0].name == "frozen_columns"
    assert "Highest segment: UHNW" in run.narrative and "as_of = 2024-06-30" in run.narrative
    files = {f["format"]: Path(f["path"]) for f in run.files}
    assert set(files) == {"pdf", "csv", "xlsx"} and "prod" in files["pdf"].parts
    from pypdf import PdfReader

    text = " ".join(p.extract_text() for p in PdfReader(files["pdf"]).pages)
    assert "aum_by_segment v1.0.0" in text and "min_aum = 5,000,000" in text and "alice" in text
    assert "About this report" in text and "Parameters for this run" in text
    completed = [r for r in read_jsonl(tmp_path / "audit" / "audit.jsonl") if r["event"] == "prod.run.completed"]
    assert completed[-1]["parameters"] == {"as_of": "2024-06-30", "min_aum": 5000000.0}
    assert completed[-1]["actor"] == "dave" and len(completed[-1]["definition_sha256"]) == 64


def test_extra_charts_are_frozen_and_drawn_in_prod(env, tmp_path):  # noqa: F811
    from tests.unit.test_workflow import VIS_OK

    pie = {"type": "pie", "x": "segment", "y": ["aum"], "series": "", "aggregation": "none", "title": "AUM share"}
    workflow, _, _ = env({"draft_sql": {"drafts": [{"sql": LITERAL_SQL, "rationale": "r", "assumptions": []}]},
                          "visualize_report": dict(VIS_OK, additional_charts=[pie])})
    status = workflow.start("AUM by segment as of 2024-12-31 above 1 million")
    status = workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})
    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "bob"})
    assert done.stage == "delivered", done.state.get("message")
    config = workflow.config
    manifest = load_manifest(config.path(config.settings.paths.exports_dir), config.app.app_id, done.request_id)
    definition, _ = freeze(workflow, manifest)
    assert [c.type for c in definition.extra_charts] == ["pie"]

    run = ProdRunner(gateway=workflow.gateway, config=load_config()).run("aum_by_segment", {}, actor="dave")
    assert [Path(p).name for p in run.chart_paths] == ["chart.png", "chart_2.png"]
    assert {c.name: c.passed for c in run.verification.checks}["chart_values [chart 2]"]


def test_parameter_validation(delivered):
    workflow, _, manifest = delivered
    definition, _ = freeze(workflow, manifest)
    assert coerce_parameters(definition, {}) == {"as_of": "2024-12-31", "min_aum": 1000000.0}  # defaults
    for bad in ({"as_of": "yesterday"}, {"min_aum": "lots"}, {"region": "EU"}):
        with pytest.raises(ReportBoxError) as error:
            coerce_parameters(definition, bad)
        assert error.value.code == "RB-PROD-004"
    bounded = definition.model_copy(update={"parameters": [
        definition.parameters[0], definition.parameters[1].model_copy(update={"minimum": 0, "maximum": 1e9})]})
    with pytest.raises(ReportBoxError):
        coerce_parameters(bounded, {"min_aum": -5})


def test_prod_refuses_tampered_definition_and_other_environment(delivered, tmp_path):
    workflow, adapter, manifest = delivered
    _, path = freeze(workflow, manifest)
    runner = ProdRunner(gateway=workflow.gateway, config=load_config())
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("1000000", "1"), encoding="utf-8")
    with pytest.raises(ReportBoxError) as error:
        runner.run("aum_by_segment")
    assert error.value.code == "RB-PROD-002"
    failed = [r for r in read_jsonl(tmp_path / "audit" / "audit.jsonl") if r["event"] == "prod.run.failed"]
    assert failed[-1]["error_code"] == "RB-PROD-002"

    path.write_text(original.replace("adapter: fake", "adapter: sqlserver"), encoding="utf-8")
    catalog_file = path.parents[2] / "catalog.yaml"  # simulate a definition frozen elsewhere
    catalog = yaml.safe_load(catalog_file.read_text(encoding="utf-8"))
    from src.reporting.catalog import file_sha256

    catalog["reports"]["aum_by_segment"]["versions"]["1.0.0"]["sha256"] = file_sha256(path)
    catalog_file.write_text(yaml.safe_dump(catalog), encoding="utf-8")
    with pytest.raises(ReportBoxError) as error:
        runner.run("aum_by_segment")
    assert error.value.code == "RB-PROD-003"
    with pytest.raises(ReportBoxError) as error:
        runner.run("no_such_report")
    assert error.value.code == "RB-PROD-001"


def test_prod_invariants_block_delivery(delivered, tmp_path):
    workflow, adapter, manifest = delivered
    freeze(workflow, manifest)
    adapter.rows = [{"segment": "UHNW", "total": 1.0}]  # schema drift: columns differ from the frozen ones
    with pytest.raises(ReportBoxError) as error:
        ProdRunner(gateway=workflow.gateway, config=load_config()).run("aum_by_segment")
    assert error.value.code == "RB-VERIFY-001" and "frozen_columns" in error.value.message
    assert not list((tmp_path / "exports").rglob("prod/**/*.pdf"))


def test_manifest_has_no_data_rows(delivered):
    _, _, manifest = delivered
    assert "rows" not in manifest and manifest["row_count"] == 2 and len(manifest["rows_hash"]) == 64
    assert json.dumps(manifest)  # plain JSON


def test_parameter_values_in_the_title_become_placeholders():
    from src.reporting.narrative import params_text, render_title, template_title

    title = template_title("Top 10 customers as of 2024-12-31 above 10 million", PARAMS)
    assert title == "Top 10 customers as of {{ as_of }} above 10 million"
    assert render_title(title, {"as_of": "2024-06-30"}) == "Top 10 customers as of 2024-06-30 above 10 million"
    assert params_text({"as_of": "2024-06-30", "min_aum": 5000000.0}) == "as_of = 2024-06-30, min_aum = 5,000,000"
