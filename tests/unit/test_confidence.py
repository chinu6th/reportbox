"""Business intent, metadata match and SQL validation confidence: shown at SQL review, logged, in the case log."""
from src.contracts import SQLCandidate
from src.observability import setup_logging
from src.tools.case_report import load_case, to_markdown
from src.workflow.confidence import confidence_scores, level
from tests.unit.test_workflow import env  # noqa: F401  (fixture)

SQL = "SELECT t.region, SUM(t.amount) AS total FROM sales.orders t GROUP BY t.region"


def candidate(**kwargs) -> SQLCandidate:
    values = {"candidate_id": "c1", "sql": SQL, "dialect": "postgres", "hard_checks": {"validation": True},
              "soft_scores": {"semantic": 0.9, "evidence": 1.0, "simplicity": 1.0}, "total_score": 0.95}
    return SQLCandidate(**{**values, **kwargs})


def state(conflicts=(), clarifications=None, evidence_score=0.8):
    return {"context": {"conflicts": list(conflicts)}, "clarifications": clarifications or {},
            "evidence": [{"source_id": "glossary:amount", "score": evidence_score, "text": "amount"},
                         {"source_id": "overview:0", "score": 0.4, "text": "region"}],
            "validations": {"c1": {"columns": ["sales.orders.region", "sales.orders.amount"]}}}


def test_a_clear_well_grounded_validated_request_is_high_on_all_three():
    scores = confidence_scores(state(clarifications={"which period?": "last month"}), candidate())
    assert {k: (v["score"], v["level"]) for k, v in scores.items()} == {
        "intent": (1.0, "high"), "metadata": (0.9, "high"), "sql": (0.95, "high")}
    assert scores["intent"]["basis"] == "no open questions; 1 question answered; no assumptions"
    assert "best evidence 0.80; 100% of the SQL's columns" in scores["metadata"]["basis"]
    assert scores["sql"]["name"] == "SQL validation" and "all checks passed" in scores["sql"]["basis"]


def test_open_questions_assumptions_weak_evidence_and_failed_checks_lower_the_scores():
    scores = confidence_scores(
        state(conflicts=["region: AMBIGUOUS - store region or customer region?", "context truncated"],
              evidence_score=0.3),
        candidate(assumptions=["latest month", "net amount"], hard_checks={"validation": True, "period": False},
                  soft_scores={"semantic": 0.5, "evidence": 0.5, "simplicity": 1.0}, total_score=0.6))
    assert scores["intent"]["score"] == 0.55 and scores["intent"]["level"] == "low"
    assert "1 open question" in scores["intent"]["basis"] and "2 assumptions" in scores["intent"]["basis"]
    assert scores["metadata"]["score"] == 0.45 and scores["metadata"]["level"] == "low"
    assert scores["sql"] == {"name": "SQL validation", "score": 0.0, "level": "low", "basis": "failed checks: period"}


def test_without_evidence_or_scores_the_value_is_not_available_rather_than_guessed():
    no_evidence = {**state(), "evidence": []}
    edited = candidate(soft_scores={}, total_score=0.0, stage="edit")
    scores = confidence_scores(no_evidence, edited)
    assert scores["metadata"]["score"] is None and scores["metadata"]["level"] == "n/a"
    assert scores["sql"]["score"] is None and "edited by the reviewer" in scores["sql"]["basis"]
    assert level(0.8, 0.8, 0.6) == "high" and level(0.6, 0.8, 0.6) == "medium" and level(0.59, 0.8, 0.6) == "low"


def test_scores_reach_the_sql_review_the_log_and_the_case_report(env):  # noqa: F811
    setup_logging()
    workflow, _, _ = env()
    status = workflow.start("Top 10 customers by AUM")
    confidence = status.payload["confidence"]
    assert set(confidence) == {"intent", "metadata", "sql"}
    assert confidence["intent"]["basis"].endswith("1 assumption made by the SQL")  # "latest month-end"
    assert all(0 <= c["score"] <= 1 for c in confidence.values())
    assert confidence["sql"]["score"] == round(status.payload["score"], 2)

    edited = "SELECT c.segment, COUNT(*) AS n FROM public.dim_customer c GROUP BY c.segment"
    status = workflow.resume(status.request_id, {"decision": "edit", "sql": edited})
    assert status.payload["confidence"]["sql"]["score"] is None  # passed validation, not scored

    case = load_case(status.request_id)
    assert [row["candidate_id"] for row in case.confidence] == ["m1-d1", "edit-1"]
    assert case.confidence[0]["sql"].endswith(("high", "medium", "low")) and case.confidence[1]["sql"] == "-"
    assert "## Confidence" in to_markdown(case)


def test_every_number_comes_from_the_settings():
    from src.config.schemas import ConfidenceConfig, SimplicityCosts
    from src.workflow.tot import simplicity

    strict = ConfidenceConfig(high=0.95, medium=0.9, open_question_cost=0.5, assumption_cost=0.2, evidence_weight=1.0)
    scores = confidence_scores(state(conflicts=["x: AMBIGUOUS - a or b?"]), candidate(assumptions=["one"]), strict)
    assert scores["intent"]["score"] == 0.3 and scores["metadata"]["score"] == 0.8  # 1 - 0.5 - 0.2; best evidence only
    assert scores["sql"]["level"] == "high" and scores["metadata"]["level"] == "low"
    joined = "SELECT a FROM t JOIN u ON t.id = u.id JOIN v ON v.id = t.id"
    assert simplicity(joined, "postgres") == round(1 / 1.2, 4)
    assert simplicity(joined, "postgres", SimplicityCosts(join=0.5)) == 0.5
