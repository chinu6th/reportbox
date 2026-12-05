"""Typed contracts and the append-only audit trail."""
import pytest
from pydantic import ValidationError

from src.audit import audit_event
from src.contracts import ChartSpec, ReportDefinition, Requirement, SQLCandidate, sha256_text
from src.observability import Event, request_context
from tests.conftest import read_jsonl


def test_sql_candidate_hash_is_computed():
    candidate = SQLCandidate(candidate_id="c1", sql="SELECT 1 ", dialect="postgresql")
    assert candidate.sql_hash == sha256_text("SELECT 1")


def test_sql_candidate_rejects_wrong_hash():
    with pytest.raises(ValidationError):
        SQLCandidate(candidate_id="c1", sql="SELECT 1", dialect="postgresql", sql_hash="0" * 64)


def test_report_definition_requires_matching_hash():
    common = dict(app_id="a", report_id="top_customers", version="1.0.0", title="Top", adapter="postgresql",
                  dialect="postgresql", sql="SELECT 1", chart=ChartSpec(type="table"))
    ReportDefinition(sql_hash=sha256_text("SELECT 1"), **common)
    with pytest.raises(ValidationError):
        ReportDefinition(sql_hash=sha256_text("SELECT 2"), **common)


def test_contracts_reject_unknown_fields():
    with pytest.raises(ValidationError):
        Requirement(request_id="r", app_id="a", title="t", intent="i", unexpected=True)


def test_audit_is_append_only_and_correlated(tmp_path):
    path = tmp_path / "audit" / "audit.jsonl"
    with request_context("RB-TEST-AUDIT"):
        audit_event(Event.APPROVAL_SQL_GRANTED, actor="requester", sql_hash="abc", db_password="pw")
    first_line = path.read_text(encoding="utf-8").splitlines()[0]
    audit_event(Event.DB_EXECUTED, row_count=3)

    records = read_jsonl(path)
    assert path.read_text(encoding="utf-8").splitlines()[0] == first_line
    assert [r["event"] for r in records] == ["approval.sql.granted", "db.executed"]
    assert records[0]["request_id"] == "RB-TEST-AUDIT"
    assert records[0]["actor"] == "requester"
    assert records[0]["db_password"] == "***"
    assert records[1]["request_id"] is None


def test_audit_rejects_unknown_event():
    with pytest.raises(ValueError):
        audit_event("not.an.event")
