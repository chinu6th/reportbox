"""Authoring workflow (LangGraph) with a scripted LLM, fake retriever and in-memory database."""
import json
import re
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from src.config import load_config
from src.contracts import Evidence, sha256_text
from src.db.adapters import register_adapter
from src.db.gateway import DatabaseGateway
from src.db.service import ReadQueryService
from src.llm import register_provider
from src.observability import setup_logging
from src.safety import Policy
from src.workflow import ReportWorkflow
from tests.conftest import read_jsonl
from tests.fakes import FAKE_LLM, FakeAdapter, LocalClient, fake_profile

GOOD_SQL = ("SELECT c.customer_id, SUM(f.aum_value) AS total_aum FROM public.fact_portfolio f "
            "JOIN public.dim_customer c ON c.customer_id = f.customer_id GROUP BY c.customer_id "
            "ORDER BY total_aum DESC LIMIT 10")
ALT_SQL = ("WITH t AS (SELECT f.customer_id, SUM(f.aum_value) AS total_aum FROM public.fact_portfolio f "
           "GROUP BY f.customer_id) SELECT customer_id, total_aum FROM t ORDER BY total_aum DESC LIMIT 10")
INTERPRET_OK = {
    "title": "Top customers", "intent": "Top 10 customers by AUM", "measures": ["AUM"], "dimensions": ["customer"],
    "filters": [], "time_scope": "latest month-end", "sort": [{"by": "AUM", "direction": "desc"}], "limit": 10,
    "output": "bar", "ambiguities": [], "undefined_terms": [], "is_write_request": False, "refusal_reason": "",
}
MAPPINGS = {"mappings": [
    {"terms": [{"term": "AUM", "target": "public.fact_portfolio.aum_value"},
               {"term": "customer", "target": "public.dim_customer.customer_id"}], "rationale": "[column:aum]"},
    {"terms": [{"term": "AUM", "target": "public.nope.x"}], "rationale": "invented object"},
]}
DRAFTS = {"drafts": [
    {"sql": GOOD_SQL, "rationale": "join fact to customer", "assumptions": ["latest month-end"]},
    {"sql": "SELECT bogus FROM public.dim_customer", "rationale": "broken", "assumptions": []},
    {"sql": ALT_SQL, "rationale": "cte form", "assumptions": []},
]}
REPAIR = {"sql": "SELECT c.customer_id, SUM(f.aum_value) AS aum FROM public.fact_portfolio f JOIN public.dim_customer c "
                 "ON c.customer_id = f.customer_id GROUP BY c.customer_id", "rationale": "fixed column", "assumptions": []}
# FakeAdapter rows: UHNW 12,000,000.50 and HNW 5,000,000.00 (2024-12-31)
VIS_OK = {
    "title": "AUM by segment", "summary": "UHNW holds the highest AUM at 12.0 million; total AUM is 17.0 million.",
    "insights": [{"text": "HNW holds 5,000,000.", "claimed_values": [5000000]},
                 {"text": "UHNW accounts for 70.6% of the total.", "claimed_values": [70.6]}],
    "chart": {"type": "bar", "x": "segment", "y": ["aum"], "series": "", "aggregation": "none", "title": "AUM"},
    "table_columns": ["segment", "aum"],
}
VIS_FABRICATED = dict(VIS_OK, summary="Total AUM is 99 million.")
VIS_WRONG_TOP = dict(VIS_OK, summary="HNW holds the highest AUM.")


def judge(user: str) -> dict:
    ids = re.findall(r'"candidate_id": "([^"]+)"', user)
    return {"scores": [{"candidate_id": i, "semantic": 0.95 if i.endswith("d1") else 0.5, "reason": "ok"} for i in ids]}


class ScriptedModel:
    """Answers by the TASK line of the system prompt; lists are consumed in order (last item repeats)."""

    def __init__(self, routes: dict) -> None:
        self.routes = {k: (list(v) if isinstance(v, list) else v) for k, v in routes.items()}
        self.calls: list[tuple[str, str]] = []

    def invoke(self, messages):
        task = re.search(r"TASK: (\w+)", messages[0].content).group(1)
        user = messages[1].content
        self.calls.append((task, user))
        route = self.routes[task]
        if callable(route):
            value = route(user)
        elif isinstance(route, list):
            value = route.pop(0) if len(route) > 1 else route[0]
        else:
            value = route
        return AIMessage(content=value if isinstance(value, str) else json.dumps(value))

    def tasks(self) -> list[str]:
        return [task for task, _ in self.calls]



EVIDENCE = [
    Evidence(source_id="column:public.fact_portfolio.aum_value", doc_type="column", table="public.fact_portfolio",
             column="aum_value", index_version="vtest", score=0.8,
             text="Column public.fact_portfolio.aum_value: AUM balance. Join dim_customer on customer_id."),
    Evidence(source_id="glossary:aum", doc_type="glossary", table="public.fact_portfolio", column="aum_value",
             index_version="vtest", score=0.7, text="Business term: AUM\nDefinition: balance."),
]


class FakeRetriever:
    index_version = "vtest"

    def __init__(self, evidence=None) -> None:
        self.evidence = EVIDENCE if evidence is None else evidence
        self.queries: list[str] = []

    def search(self, query, top_k=None):
        self.queries.append(query)
        return list(self.evidence)


class FailingExplainAdapter(FakeAdapter):
    def explain(self, sql, params=None):
        from src.observability import ReportBoxError

        raise ReportBoxError("RB-DB-003", "operator does not exist")


@pytest.fixture
def env(config_dir, edit_yaml, monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__TOT__DRAFTS_PER_MAPPING", "3")

    def llm(data):
        data["providers"]["fake"] = {}
        data["defaults"].update({"provider": "fake", "model": "scripted", "retries": 0, "retry_backoff_s": 0})

    edit_yaml(config_dir / "llm.yaml", llm)
    register_adapter("fake", FakeAdapter)

    def make(routes=None, *, evidence=None, adapter=None):
        defaults = {"interpret_request": INTERPRET_OK, "propose_mappings": MAPPINGS, "draft_sql": DRAFTS,
                    "repair_sql": REPAIR, "judge_sql": judge, "visualize_report": VIS_OK}
        defaults.update(routes or {})
        model = ScriptedModel(defaults)
        FAKE_LLM["model"] = model
        adapter = adapter or FakeAdapter()
        policy = Policy(version="t-1", pii_columns=["dim_customer.name"])
        service = ReadQueryService(adapter, adapter.profile, policy)
        gateway = DatabaseGateway(LocalClient(service), adapter.profile, policy)
        workflow = ReportWorkflow(retriever=FakeRetriever(evidence), gateway=gateway, config=load_config())
        return workflow, model, adapter

    return make


def test_happy_path_pauses_for_sql_approval_then_executes(env, tmp_path):
    setup_logging()
    workflow, model, adapter = env(adapter=FakeAdapter(fake_profile(max_rows=50, preview_rows=2)))
    status = workflow.start("Top 10 customers by AUM")
    assert status.stage == "awaiting_sql_approval"
    payload = status.payload
    assert payload["candidate_id"] == "m1-d1" and payload["sql"] == GOOD_SQL
    assert payload["sql_hash"] == sha256_text(GOOD_SQL)
    assert payload["assumptions"] == ["latest month-end"]
    assert payload["tables"] == ["public.dim_customer", "public.fact_portfolio"]
    assert sorted(a["candidate_id"] for a in payload["alternatives"]) == ["m1-d2-r", "m1-d3"]  # beam of 3
    assert adapter.calls and all(c["op"] == "explain" for c in adapter.calls)  # nothing executed yet

    # the broken draft was pruned, repaired, and the invented mapping never reached drafting
    candidates = {c["candidate_id"]: c for c in status.state["candidates"]}
    assert candidates["m1-d2"]["pruned"] and "RB-SQL-007" in candidates["m1-d2"]["prune_reason"]
    assert "m1-d2-r" in candidates and not candidates["m1-d2-r"]["pruned"]
    assert not any(cid.startswith("m2") for cid in candidates)
    assert model.tasks() == ["interpret_request", "propose_mappings", "draft_sql", "repair_sql", "judge_sql"]

    review = workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})
    assert review.stage == "awaiting_report_approval" and not review.done
    assert review.state["result"]["row_count"] == 2
    assert review.state["approval_ref"] == f"APR-{status.request_id}-1"
    assert adapter.calls[-1]["op"] == "execute"
    assert adapter.calls[-1]["max_rows"] > 2  # the report runs on the full dataset, not the preview
    assert review.payload["verification"]["passed"], review.payload["verification"]["issues"]
    assert review.payload["report"]["chart"]["type"] == "bar" and review.payload["chart_path"].endswith("chart_v1.png")

    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "bob"})
    assert done.stage == "delivered" and done.done
    formats = {f["format"]: f for f in done.state["deliverables"]}
    assert set(formats) == {"pdf", "csv", "xlsx"}
    assert all(Path(f["path"]).exists() and f["bytes"] > 0 for f in formats.values())
    assert Path(formats["pdf"]["path"]).read_bytes().startswith(b"%PDF")
    assert status.request_id in Path(formats["pdf"]["path"]).name

    audit = [r for r in read_jsonl(tmp_path / "audit" / "audit.jsonl") if r["request_id"] == status.request_id]
    events = [r["event"] for r in audit]
    assert events[:2] == ["request.received", "approval.sql.granted"] and "db.executed" in events
    granted = next(r for r in audit if r["event"] == "approval.sql.granted")
    assert granted["actor"] == "alice" and granted["sql_hash"] == sha256_text(GOOD_SQL)
    assert events[-3:] == ["approval.report.granted", "delivery.exported", "request.closed"]
    report_granted = next(r for r in audit if r["event"] == "approval.report.granted")
    assert report_granted["actor"] == "bob" and report_granted["report_hash"] == review.payload["report_hash"]

    log = read_jsonl(tmp_path / "logs" / "requests" / f"{status.request_id}.jsonl")
    steps = [(line["step"], line["event"]) for line in log if line["event"] and line["event"].startswith("step.")]
    assert ("approve_sql", "step.completed") in steps and ("execute", "step.completed") in steps
    assert not any(event == "step.failed" for _, event in steps)
    received = next(line for line in log if line["event"] == "request.received")
    assert received["prompt_versions"]["sql_generator.draft"] == "1.5.0"
    assert received["llm_profiles"]["sql_generator"] == "fake:scripted"
    assert received["index_version"] == "vtest"


def test_clarification_round_then_continues(env):
    ambiguous = dict(INTERPRET_OK, ambiguities=["Best by AUM, revenue or NNA?"], measures=[])
    workflow, model, _ = env({"interpret_request": [ambiguous, INTERPRET_OK]})
    status = workflow.start("Show our best customers")
    assert status.stage == "awaiting_clarification"
    assert status.payload["questions"] == ["Best by AUM, revenue or NNA?"]
    assert "propose_mappings" not in model.tasks()  # no SQL before the answer
    status = workflow.resume(status.request_id, {"Best by AUM, revenue or NNA?": "By AUM, latest month"})
    assert status.stage == "awaiting_sql_approval"
    assert status.state["clarifications"] == {"Best by AUM, revenue or NNA?": "By AUM, latest month"}
    assert "By AUM, latest month" in model.calls[1][1]  # the answer reached the interpreter


def test_too_many_clarification_rounds_escalate(env, monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__WORKFLOW__MAX_CLARIFICATION_ROUNDS", "1")
    first = dict(INTERPRET_OK, ambiguities=["Which period?"])
    second = dict(INTERPRET_OK, ambiguities=["Which segment?"])  # a new question each round
    workflow, _, _ = env({"interpret_request": [first, second]})
    status = workflow.start("Show something")
    status = workflow.resume(status.request_id, "whatever")
    assert status.stage == "escalated" and "still ambiguous" in status.payload["reason"]


def test_write_request_is_refused_without_sql(env, tmp_path):
    workflow, model, adapter = env({"interpret_request": dict(INTERPRET_OK, is_write_request=False)})
    status = workflow.start("UPDATE dim_account SET status = 'Active' and show them")
    assert status.stage == "refused" and status.done
    assert model.tasks() == ["interpret_request"] and adapter.calls == []
    audit = read_jsonl(tmp_path / "audit" / "audit.jsonl")
    assert audit[-1]["event"] == "request.closed" and audit[-1]["outcome"] == "refused"


def test_undefined_metric_escalates_and_names_it(env):
    workflow, model, _ = env({"interpret_request": dict(INTERPRET_OK, undefined_terms=["risk-adjusted profitability"])})
    status = workflow.start("Customer risk-adjusted profitability")
    assert status.stage == "escalated"
    assert "risk-adjusted profitability" in status.payload["reason"]
    assert "will not be invented" in status.payload["reason"]
    assert "propose_mappings" not in model.tasks()
    closed = workflow.resume(status.request_id, {"action": "cancel"})
    assert closed.stage == "cancelled" and closed.done


def test_weak_evidence_escalates_and_rephrase_restarts(env):
    weak = [Evidence(source_id="x", doc_type="overview", index_version="vtest", text="unrelated", score=0.05)]
    workflow, model, _ = env(evidence=weak)
    status = workflow.start("Something odd")
    assert status.stage == "escalated" and "weak evidence" in status.payload["reason"]
    workflow._retriever.evidence = EVIDENCE
    status = workflow.resume(status.request_id, {"action": "rephrase", "text": "Top 10 customers by AUM"})
    assert status.stage == "awaiting_sql_approval"
    assert status.state["request_text"] == "Top 10 customers by AUM"


def test_no_valid_candidate_escalates(env):
    bad = {"drafts": [{"sql": "DROP TABLE public.dim_customer", "rationale": "x", "assumptions": []}]}
    workflow, model, _ = env({"draft_sql": bad, "repair_sql": {"sql": "DELETE FROM public.dim_customer",
                                                                "rationale": "x", "assumptions": []}})
    status = workflow.start("Top customers")
    assert status.stage == "escalated" and "No SQL candidate passed" in status.payload["reason"]
    assert "judge_sql" not in model.tasks()


def test_explain_failure_prunes_candidates(env):
    workflow, _, _ = env(adapter=FailingExplainAdapter())
    status = workflow.start("Top customers")
    assert status.stage == "escalated"
    candidates = status.state["candidates"]
    assert all(c["pruned"] for c in candidates)
    valid = [c for c in candidates if c["hard_checks"].get("validation")]
    assert valid and all("RB-DB-003" in c["prune_reason"] for c in valid)


def test_low_score_escalates(env):
    low = lambda user: {"scores": [{"candidate_id": i, "semantic": 0.0, "reason": "wrong"}  # noqa: E731
                                   for i in re.findall(r'"candidate_id": "([^"]+)"', user)]}
    workflow, _, _ = env({"judge_sql": low})
    status = workflow.start("Top customers")
    assert status.stage == "escalated" and "below the minimum" in status.payload["reason"]


def test_edit_requires_new_approval_and_invalid_edit_is_refused(env):
    workflow, _, adapter = env()
    status = workflow.start("Top customers")
    original = status.payload["sql_hash"]

    status = workflow.resume(status.request_id, {"decision": "edit", "sql": "DELETE FROM public.dim_customer"})
    assert status.stage == "awaiting_sql_approval" and status.payload["sql_hash"] == original
    assert "rejected by validation" in status.payload["note"]

    edited = "SELECT c.segment, COUNT(*) AS n FROM public.dim_customer c GROUP BY c.segment"
    status = workflow.resume(status.request_id, {"decision": "edit", "sql": edited})
    assert status.stage == "awaiting_sql_approval"
    assert status.payload["sql"] == edited and status.payload["sql_hash"] == sha256_text(edited)
    assert not any(c["op"] == "execute" for c in adapter.calls)

    done = workflow.resume(status.request_id, "approve")
    assert done.stage == "awaiting_report_approval"
    assert done.state["approval_ref"].endswith("-3")  # edit, edit, approve recorded
    assert "public.dim_customer" in adapter.calls[-1]["sql"]


def test_choose_alternative(env):
    workflow, _, _ = env()
    status = workflow.start("Top customers")
    status = workflow.resume(status.request_id, {"decision": "choose", "candidate_id": "m1-d3"})
    assert status.payload["candidate_id"] == "m1-d3"
    assert "m1-d1" in [a["candidate_id"] for a in status.payload["alternatives"]]


def test_reject_regenerates_with_feedback_then_escalates(env, monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__WORKFLOW__MAX_SQL_REJECTIONS", "1")
    workflow, model, _ = env()
    status = workflow.start("Top customers")
    status = workflow.resume(status.request_id, {"decision": "reject", "comment": "Use the latest month only"})
    assert status.stage == "awaiting_sql_approval"
    assert "Use the latest month only" in model.calls[-3][1]  # feedback reached the mapping prompt
    status = workflow.resume(status.request_id, {"decision": "reject", "comment": "still wrong"})
    assert status.stage == "escalated" and "rejected 2 times" in status.payload["reason"]


def test_resume_when_not_waiting_is_an_error(env):
    workflow, _, _ = env({"interpret_request": dict(INTERPRET_OK, is_write_request=True)})
    status = workflow.start("delete everything")
    with pytest.raises(ValueError):
        workflow.resume(status.request_id, "approve")


def test_tot_scoring_helpers():
    from src.contracts import Requirement, SQLContext
    from src.workflow.tot import evidence_coverage, simplicity

    simple = simplicity("SELECT a FROM t", "postgres")
    joined = simplicity("SELECT a FROM t JOIN u ON t.id = u.id JOIN v ON v.id = t.id", "postgres")
    nested = simplicity("SELECT a FROM (SELECT a FROM t) s", "postgres")
    assert simple == 1.0 and simple > joined > 0 and simple > nested
    context = SQLContext(requirement=Requirement(request_id="r", app_id="a", title="t", intent="i"),
                         evidence=EVIDENCE, tables=[], dialect="postgresql", policy_version="p")
    assert evidence_coverage(["public.fact_portfolio.aum_value", "public.dim_customer.customer_id"], context) == 1.0
    assert evidence_coverage(["public.dim_product.issuer"], context) == 0.0
    assert evidence_coverage([], context) == 1.0


# --------------------------------------------------------------------------- Phase 5: report, verification, delivery
def to_report_review(workflow):
    status = workflow.start("Top 10 customers by AUM")
    return workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})


def test_verifier_failure_loops_back_to_visualizer_with_issues(env):
    workflow, model, _ = env({"visualize_report": [VIS_FABRICATED, VIS_OK]})
    review = to_report_review(workflow)
    assert review.stage == "awaiting_report_approval"
    assert model.tasks().count("visualize_report") == 2
    retry_prompt = [user for task, user in model.calls if task == "visualize_report"][1]
    assert "numbers_traceable" in retry_prompt and "99 million" in retry_prompt  # the issue reached Agent C
    assert review.state["fix_rounds"] == 1 and review.payload["verification"]["passed"]


def test_wrong_top_entity_is_caught_and_escalates_after_fix_limit(env, monkeypatch, tmp_path):
    monkeypatch.setenv("RB__SETTINGS__WORKFLOW__MAX_FIX_LOOPS", "1")
    workflow, model, adapter = env({"visualize_report": VIS_WRONG_TOP})
    review = to_report_review(workflow)
    assert review.stage == "escalated"
    assert "ranking_claims" in review.payload["reason"] and "HNW" in review.payload["reason"]
    assert model.tasks().count("visualize_report") == 2  # first try + 1 fix
    assert not (tmp_path / "exports").exists() or not list((tmp_path / "exports").rglob("*.pdf"))  # nothing delivered


def test_report_reject_goes_back_to_visualizer_and_sql_reject_to_generator(env):
    workflow, model, _ = env()
    review = to_report_review(workflow)
    first_hash = review.payload["report_hash"]
    again = workflow.resume(review.request_id, {"decision": "reject", "comment": "Use a pie chart"})
    assert again.stage == "awaiting_report_approval"
    assert "Use a pie chart" in [u for t, u in model.calls if t == "visualize_report"][-1]
    assert again.payload["report_hash"] == first_hash  # same spec, same data -> same fingerprint
    assert again.payload["chart_path"].endswith("chart_v2.png")

    back = workflow.resume(review.request_id, {"decision": "reject", "target": "sql", "comment": "wrong period"})
    assert back.stage == "awaiting_sql_approval"
    assert back.state.get("report") is None  # the old report is discarded
    assert "wrong period" in [u for t, u in model.calls if t == "propose_mappings"][-1]


def test_report_cancel_closes_without_delivery(env):
    workflow, _, _ = env()
    review = to_report_review(workflow)
    done = workflow.resume(review.request_id, {"decision": "cancel"})
    assert done.stage == "cancelled" and done.done and not done.state.get("deliverables")


def test_extra_charts_are_drawn_verified_shown_and_delivered(env):
    extra = [{"type": "pie", "x": "segment", "y": ["aum"], "series": "", "aggregation": "none", "title": "AUM share"},
             dict(VIS_OK["chart"]),                                   # repeats the main chart: dropped
             {"type": "table", "x": "", "y": [], "series": "", "aggregation": "none", "title": ""}]  # dropped
    workflow, model, _ = env({"visualize_report": dict(VIS_OK, additional_charts=extra)})
    status = workflow.start("Show AUM by segment")
    review = workflow.resume(status.request_id, "approve")
    assert review.stage == "awaiting_report_approval", review.state.get("escalation")
    assert [c["type"] for c in review.payload["report"]["extra_charts"]] == ["pie"]
    paths = review.payload["chart_paths"]
    assert [Path(p).name for p in paths] == ["chart_v1.png", "chart_v1_2.png"] and all(Path(p).exists() for p in paths)
    checks = {c["name"]: c["passed"] for c in review.payload["verification"]["checks"]}
    assert checks["chart_values"] and checks["chart_values [chart 2]"]
    done = workflow.resume(status.request_id, "approve")
    assert done.stage == "delivered"
    pdf = next(Path(f["path"]) for f in done.state["deliverables"] if f["format"] == "pdf")
    from pypdf import PdfReader

    drawn = [image for page in PdfReader(pdf).pages for image in page.images]
    assert len(drawn) == 2  # both charts are in the PDF


def test_pii_result_columns_are_masked_before_the_llm_and_exports(env):
    rows = [{"name": "Alice Example", "aum": 3000000.0}, {"name": "Bob Example", "aum": 1000000.0}]
    sql = "SELECT c.name, SUM(f.aum_value) AS aum FROM public.fact_portfolio f JOIN public.dim_customer c " \
          "ON c.customer_id = f.customer_id GROUP BY c.name ORDER BY aum DESC LIMIT 10"
    vis = {"title": "AUM by client", "summary": "Two clients hold 4.0 million in total.", "insights": [],
           "chart": {"type": "bar", "x": "name", "y": ["aum"], "series": "", "aggregation": "none", "title": ""},
           "table_columns": ["name", "aum"]}
    workflow, model, _ = env({"draft_sql": {"drafts": [{"sql": sql, "rationale": "r", "assumptions": []}]},
                              "visualize_report": vis}, adapter=FakeAdapter(rows=rows))
    status = workflow.start("AUM by client")
    assert status.payload["pii_output_columns"] == ["name"] and status.payload["pii_masking"] == "pseudonym"
    review = workflow.resume(status.request_id, "approve")
    assert review.state["masked_columns"] == ["name"]
    names = [r["name"] for r in review.state["result"]["rows"]]
    assert all(n.startswith("masked-") for n in names) and len(set(names)) == 2
    llm_input = [u for t, u in model.calls if t == "visualize_report"][0]
    assert "Alice" not in llm_input and "Bob" not in llm_input
    done = workflow.resume(status.request_id, "approve")
    csv_path = next(Path(f["path"]) for f in done.state["deliverables"] if f["format"] == "csv")
    assert "Alice" not in csv_path.read_text(encoding="utf-8")


def test_delivery_gate_blocks_a_tampered_report(env):
    workflow, _, _ = env()
    review = to_report_review(workflow)
    config = workflow._cfg(review.request_id)
    tampered = dict(review.state["result"], rows=[dict(r, aum=r["aum"] * 2) for r in review.state["result"]["rows"]])
    # simulate the data changing after verification (e.g. a tampered checkpoint), then return to the review pause
    workflow.graph.update_state(config, {"result": tampered}, as_node="verify")
    workflow.graph.invoke(None, config)
    assert workflow.status(review.request_id).stage == "awaiting_report_approval"
    done = workflow.resume(review.request_id, "approve")
    assert done.stage == "failed" and done.state["error_code"] == "RB-APPROVAL-003"
    assert not done.state.get("deliverables")


@pytest.mark.parametrize("text, proposed, expected", [
    ("Monthly revenue trend for 2024", "table", None),   # the model guessed; the requester did not ask
    ("Show revenue as a line chart", None, "line"),
    ("Top 10 customers in a table", "bar", "table"),
    ("pie or bar?", "pie", "pie"),
    ("baseline values", "line", None),
])
def test_output_preference_only_when_requested(text, proposed, expected):
    from src.agents.interpreter import requested_output

    assert requested_output(text, proposed) == expected



def test_mapping_targets_may_be_expressions_over_known_columns():
    from src.workflow.tot import unknown_references

    allowed = {"public.dim_account", "public.dim_account.account_id", "public.dim_account.account_type"}
    assert unknown_references("public.dim_account.account_type", allowed) == []
    assert unknown_references("COUNT(public.dim_account.account_id)", allowed) == []
    assert unknown_references("count(dim_account.account_id)", allowed) == []
    assert unknown_references("count(*)", allowed) == []
    assert unknown_references("SUM(public.dim_account.balance)", allowed) == ["public.dim_account.balance"]
    assert unknown_references("number of accounts", allowed)                  # names no column
    assert unknown_references("COUNT(DISTINCT a.account_id)", allowed) == []  # alias.column
    assert unknown_references("COUNT(account_id)", allowed) == []             # bare column
    assert unknown_references("a.email", allowed) == ["a.email"]              # invented column, even via an alias
    assert unknown_references("dim_account.customer_id", allowed) == ["dim_account.customer_id"]  # wrong table



def test_draft_that_ignores_its_mapping_is_pruned(env):
    # mapping says AUM -> aum_value; a draft that answers with revenue (e.g. copied from a sample) is pruned
    revenue = ("SELECT c.customer_id, SUM(f.revenue) AS total FROM public.fact_portfolio f JOIN public.dim_customer c "
               "ON c.customer_id = f.customer_id GROUP BY c.customer_id")
    workflow, _, _ = env({"draft_sql": {"drafts": [{"sql": revenue, "rationale": "sample", "assumptions": []},
                                                   {"sql": GOOD_SQL, "rationale": "mapped", "assumptions": []}]}})
    status = workflow.start("Top 10 customers by AUM")
    candidates = {c["candidate_id"]: c for c in status.state["candidates"]}
    assert candidates["m1-d1"]["pruned"] and "RB-SQL-010" in candidates["m1-d1"]["prune_reason"]
    assert "public.fact_portfolio.aum_value" in candidates["m1-d1"]["prune_reason"]
    assert "aum_value" in status.payload["sql"]  # selected SQL answers with the mapped measure
    assert not candidates["m1-d2"]["pruned"]     # the join key customer_id on either table counts as used


def test_interpreter_never_sees_sample_queries(env):
    from src.contracts import Evidence

    sample = Evidence(source_id="sample_query:aum_by_segment", doc_type="sample_query", index_version="vtest",
                      text="-- question: AUM by segment\nSELECT segment, SUM(aum_value) ...", score=0.9)
    workflow, model, _ = env()
    workflow._retriever.evidence = [sample, *workflow._retriever.evidence]
    workflow.start("Total revenue by customer segment in 2024")
    interpreter_prompt = model.calls[0][1]
    assert "sample_query:aum_by_segment" not in interpreter_prompt
    assert "glossary:aum" in interpreter_prompt
    later = [user for task, user in model.calls if task == "draft_sql"][0]
    assert "sample_query:aum_by_segment" in later  # the SQL generator still gets proven patterns



def test_sql_search_stops_at_its_time_budget(env, monkeypatch):
    import time as clock

    real = clock.monotonic
    calls = {"n": 0}

    def slow():  # every look at the clock jumps 200 s: the budget (300 s) runs out before drafting
        calls["n"] += 1
        return real() + 200 * calls["n"]

    workflow, model, adapter = env()
    monkeypatch.setattr("src.workflow.tot.time.monotonic", slow)
    status = workflow.start("Top customers")
    assert status.stage == "escalated" and "RB-LLM-005" in status.payload["reason"]
    assert "draft_sql" not in model.tasks() and adapter.calls == []


def test_period_and_misnamed_mapping_checks():
    from src.contracts import Requirement, TimeScope
    from src.workflow.tot import misnamed_target, missing_period_values

    req = Requirement(request_id="r", app_id="a", title="t", intent="i", time_scope=TimeScope(description="2024"))
    assert missing_period_values(req, "SELECT 1 FROM t") == ["2024"]
    assert missing_period_values(req, "SELECT 1 FROM t WHERE d.year = 2024") == []
    assert missing_period_values(req, "SELECT 1 FROM t WHERE d.full_date >= '2024-01-01'") == []
    latest = req.model_copy(update={"time_scope": TimeScope(description="latest month-end")})
    assert missing_period_values(latest, "SELECT 1") == []

    columns = {"public.dim_customer.segment", "public.dim_customer.risk_profile", "public.fact_portfolio.nna_value",
               "public.fact_portfolio.aum_value", "public.dim_account.currency"}
    assert misnamed_target("risk profile", "public.dim_customer.segment", columns) == "public.dim_customer.risk_profile"
    assert misnamed_target("risk profile", "public.dim_customer.risk_profile", columns) is None
    assert misnamed_target("net new assets", "public.fact_portfolio.nna_value", columns) is None  # synonym: allowed
    assert misnamed_target("AUM", "public.fact_portfolio.aum_value", columns) is None
    assert misnamed_target("account currency", "public.dim_account.currency", columns) is None
    columns |= {"public.dim_customer.name", "public.dim_customer.customer_id"}
    assert misnamed_target("customer names", "public.dim_customer.name", columns) is None  # generic column name
    assert misnamed_target("segments", "public.dim_customer.segment", columns) is None      # plural


def test_draft_that_ignores_the_requested_year_is_pruned(env):
    workflow, _, _ = env({"interpret_request": dict(INTERPRET_OK, time_scope="2024")})
    status = workflow.start("Top 10 customers by AUM in 2024")
    pruned = [c for c in status.state["candidates"] if "RB-SQL-011" in (c["prune_reason"] or "")]
    assert pruned and status.stage == "escalated"  # the scripted drafts never filter on 2024


def test_escalation_explains_what_to_change_and_the_next_attempt_learns_from_it(env):
    bad = {"drafts": [{"sql": "DROP TABLE public.dim_customer", "rationale": "x", "assumptions": []}]}
    workflow, model, _ = env({"draft_sql": [bad, DRAFTS],
                              "repair_sql": {"sql": "DELETE FROM public.dim_customer", "rationale": "x", "assumptions": []}})
    status = workflow.start("Top customers")
    diagnosis = status.payload["diagnosis"]
    assert status.stage == "escalated" and diagnosis["problems"][0]["kind"] == "invalid_sql"
    assert diagnosis["understood"]["Measures"] == "AUM" and diagnosis["suggestion"].startswith("AUM by customer")
    status = workflow.resume(status.request_id, {"action": "rephrase", "text": diagnosis["suggestion"]})
    assert status.stage == "awaiting_sql_approval"
    retried = [user for task, user in model.calls if task == "draft_sql"][-1]
    assert "An earlier wording of this request failed validation" in retried
