"""Structured logging, correlation ids, event catalogue and error codes (P5)."""
import re

import pytest

from src.config import ROOT
from src.observability import (
    Event,
    ReportBoxError,
    all_codes,
    log_event,
    request_context,
    setup_logging,
    step,
)
from src.observability.logging import CORE_KEYS
from tests.conftest import read_jsonl


def test_every_line_has_core_keys_and_request_id(log_lines):
    setup_logging()
    with request_context("RB-TEST-001", app_id="private_banking"):
        log_event(Event.REQUEST_RECEIVED, "test request", rows=3)
    lines = log_lines()
    assert lines, "nothing was logged"
    for line in lines:
        assert set(CORE_KEYS) <= set(line)
    event = next(line for line in lines if line["event"] == "request.received")
    assert event["request_id"] == "RB-TEST-001"
    assert event["app_id"] == "private_banking"
    assert event["rows"] == 3
    assert event["env"] == "dev"


def test_per_request_file_holds_only_that_request(tmp_path):
    setup_logging()
    with request_context("RB-TEST-A"):
        log_event(Event.REQUEST_RECEIVED, "a")
    with request_context("RB-TEST-B"):
        log_event(Event.REQUEST_RECEIVED, "b")
    lines = read_jsonl(tmp_path / "logs" / "requests" / "RB-TEST-A.jsonl")
    assert [line["message"] for line in lines] == ["a"]


def test_unknown_event_is_rejected():
    with pytest.raises(ValueError):
        log_event("made.up.event")


def test_secrets_are_masked(log_lines):
    setup_logging()
    log_event(Event.REQUEST_RECEIVED, "x", api_key="sk-123", db_password="pw", nested={"secret": "s"})
    line = next(line for line in log_lines() if line["event"] == "request.received")
    assert line["api_key"] == "***"
    assert line["db_password"] == "***"
    assert line["nested"]["secret"] == "***"


def test_step_decorator_logs_duration(log_lines):
    setup_logging()

    @step("demo_step", agent="tester")
    def work():
        return 42

    with request_context("RB-TEST-STEP"):
        assert work() == 42
    events = [(line["event"], line["step"], line["agent"]) for line in log_lines() if line["step"] == "demo_step"]
    assert events == [("step.started", "demo_step", "tester"), ("step.completed", "demo_step", "tester")]
    completed = next(line for line in log_lines() if line["event"] == "step.completed")
    assert completed["duration_ms"] is not None


def test_step_failure_carries_error_code(log_lines):
    setup_logging()

    @step("failing_known")
    def known():
        raise ReportBoxError("RB-LLM-003", "provider down")

    @step("failing_unknown")
    def unknown():
        raise KeyError("boom")

    with pytest.raises(ReportBoxError):
        known()
    with pytest.raises(KeyError):
        unknown()
    failed = {line["step"]: line for line in log_lines() if line["event"] == "step.failed"}
    assert failed["failing_known"]["error_code"] == "RB-LLM-003"
    assert failed["failing_known"]["outcome"] == "fail"
    assert failed["failing_unknown"]["error_code"] == "RB-SYS-001"
    assert "KeyError" in failed["failing_unknown"]["exception"]


def test_unregistered_error_code_is_a_programming_error():
    with pytest.raises(ValueError):
        ReportBoxError("RB-XXX-999", "nope")


def test_every_error_code_is_documented():
    documented = set(re.findall(r"RB-[A-Z]+-\d{3}", (ROOT / "docs" / "error_codes.md").read_text(encoding="utf-8")))
    registered = {code.code for code in all_codes()}
    assert registered - documented == set()
