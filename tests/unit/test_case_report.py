"""Case report built from a request's log and audit lines (P5)."""
import pytest

from src.observability import setup_logging
from src.tools.case_report import list_requests, load_case, main, to_markdown
from tests.unit.test_workflow import env  # noqa: F401  (fixture)


def test_case_report_tells_the_whole_story(env, capsys):  # noqa: F811
    setup_logging()
    workflow, _, _ = env()
    status = workflow.start("Top 10 customers by AUM")
    status = workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"})
    status = workflow.resume(status.request_id, {"decision": "approve", "actor": "bob"})
    case = load_case(status.request_id)
    assert case.summary["status"] == "delivered" and case.summary["llm_calls"] == 6
    assert case.versions["prompt_versions"]["visualizer.spec"] == "1.3.0"
    assert case.versions["llm_profiles"]["sql_generator"] == "fake:scripted"
    steps = [s["step"] for s in case.steps if s["outcome"] != "paused"]
    assert steps == ["interpret", "ground", "generate_sql", "approve_sql", "execute", "visualize", "verify",
                     "approve_report", "deliver"]
    assert all(s["duration_ms"] is not None for s in case.steps)
    kinds = {c["kind"] for c in case.candidates}
    assert {"mapping", "pruned", "scored", "selected"} <= kinds
    pruned = next(c for c in case.candidates if c["kind"] == "pruned" and c["candidate_id"] == "m1-d2")
    assert "RB-SQL-007" in pruned["detail"]
    assert [(a["event"], a["actor"]) for a in case.approvals] == [("approval.sql.granted", "alice"),
                                                                  ("approval.report.granted", "bob")]
    assert case.verification[0]["event"] == "verifier.passed"
    markdown = to_markdown(case)
    for heading in ("## Steps", "## Tree-of-Thought candidates", "## Approvals", "## LLM calls"):
        assert heading in markdown
    assert list_requests()[0]["request_id"] == status.request_id
    assert main([status.request_id]) == 0 and "# Case " in capsys.readouterr().out


def test_case_report_rejects_path_like_ids():
    with pytest.raises(ValueError):
        load_case("../../etc/passwd")
