"""Authoring workflow (LangGraph) with a scripted LLM, fake retriever and in-memory database."""
import json
import re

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
from tests.fakes import FAKE_LLM, FakeAdapter, LocalClient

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
REPAIR = {"sql": "SELECT c.segment FROM public.dim_customer c", "rationale": "fixed column", "assumptions": []}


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
                    "repair_sql": REPAIR, "judge_sql": judge}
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
    workflow, model, adapter = env()
    status = workflow.start("Top 10 customers by AUM")
    assert status.stage == "awaiting_sql_approval"
    payload = status.payload
    assert payload["candidate_id"] == "m1-d1" and payload["sql"] == GOOD_SQL
    assert payload["sql_hash"] == sha256_text(GOOD_SQL)
    assert payload["assumptions"] == ["latest month-end"]
    assert payload["tables"] == ["public.dim_customer", "public.fact_portfolio"]
    assert [a["candidate_id"] for a in payload["alternatives"]] == ["m1-d3", "m1-d2-r"]  # beam of 3
    assert adapter.calls and all(c["op"] == "explain" for c in adapter.calls)  # nothing executed yet

    # the broken draft was pruned, repaired, and the invented mapping never reached drafting
    candidates = {c["candidate_id"]: c for c in status.state["candidates"]}
    assert candidates["m1-d2"]["pruned"] and "RB-SQL-007" in candidates["m1-d2"]["prune_reason"]
    assert "m1-d2-r" in candidates and not candidates["m1-d2-r"]["pruned"]
    assert not any(cid.startswith("m2") for cid in candidates)
    assert model.tasks() == ["interpret_request", "propose_mappings", "draft_sql", "repair_sql", "judge_sql"]

    done = workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})
    assert done.stage == "executed" and done.done
    assert done.state["result"]["row_count"] == 2
    assert done.state["approval_ref"] == f"APR-{status.request_id}-1"
    assert adapter.calls[-1]["op"] == "execute"

    audit = [r for r in read_jsonl(tmp_path / "audit" / "audit.jsonl") if r["request_id"] == status.request_id]
    events = [r["event"] for r in audit]
    assert events[:2] == ["request.received", "approval.sql.granted"] and "db.executed" in events
    granted = next(r for r in audit if r["event"] == "approval.sql.granted")
    assert granted["actor"] == "alice" and granted["sql_hash"] == sha256_text(GOOD_SQL)

    log = read_jsonl(tmp_path / "logs" / "requests" / f"{status.request_id}.jsonl")
    steps = [(line["step"], line["event"]) for line in log if line["event"] and line["event"].startswith("step.")]
    assert ("approve_sql", "step.completed") in steps and ("execute", "step.completed") in steps
    assert not any(event == "step.failed" for _, event in steps)
    received = next(line for line in log if line["event"] == "request.received")
    assert received["prompt_versions"]["sql_generator.draft"] == "1.2.0"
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
    assert done.stage == "executed"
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
