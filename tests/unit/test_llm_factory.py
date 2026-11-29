"""Per-agent LLM clients: parameters, retries, logging, disabled mode (P1)."""
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage

from src.config import load_config
from src.contracts import ReportSpec
from src.llm import get_llm, register_provider
from src.observability import ReportBoxError, request_context, setup_logging

_holder: dict = {}


class FlakyModel:
    """Fails a given number of times, then answers."""

    def __init__(self, failures: int, response: str) -> None:
        self.failures = failures
        self.response = response
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("provider unreachable")
        return AIMessage(
            content=self.response,
            usage_metadata={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
        )


register_provider("fake", lambda provider, profile, cfg: _holder["model"])


@pytest.fixture
def fake_llm_config(config_dir, edit_yaml):
    def mutate(data):
        data["providers"]["fake"] = {}
        data["defaults"].update({"provider": "fake", "model": "fake-model", "retry_backoff_s": 0})

    edit_yaml(config_dir / "llm.yaml", mutate)
    return config_dir


def test_client_uses_agent_profile(fake_llm_config):
    client = get_llm("sql_generator")
    assert client.profile.temperature == 0.4
    assert client.label == "fake:fake-model"


def test_run_prompt_logs_prompt_model_and_tokens(fake_llm_config, log_lines):
    setup_logging()
    _holder["model"] = FlakyModel(0, "plain answer")
    with request_context("RB-TEST-LLM"):
        text = get_llm("interpreter").run_prompt("legacy.plan", app_name="Demo", title="T", description="D")
    assert text == "plain answer"
    line = next(line for line in log_lines() if line["event"] == "llm.call.completed")
    assert line["request_id"] == "RB-TEST-LLM"
    assert line["agent"] == "interpreter"
    assert line["model"] == "fake-model"
    assert line["prompt_id"] == "legacy.plan"
    assert line["prompt_version"] == "0.1.0"
    assert line["tokens_in"] == 11 and line["tokens_out"] == 7
    assert "prompt_user" not in line  # prompt bodies are off by default


def test_retry_then_success(fake_llm_config, log_lines):
    setup_logging()
    model = FlakyModel(1, "ok")
    _holder["model"] = model
    assert get_llm("interpreter").run("s", "u") == "ok"
    assert model.calls == 2
    events = [line["event"] for line in log_lines() if line["event"].startswith("llm.")]
    assert events == ["llm.call.retry", "llm.call.completed"]


def test_retries_exhausted_raises_coded_error(fake_llm_config, log_lines):
    setup_logging()
    model = FlakyModel(10, "never")
    _holder["model"] = model
    with pytest.raises(ReportBoxError) as error:
        get_llm("interpreter").run("s", "u")
    assert error.value.code == "RB-LLM-003"
    assert model.calls == load_config().llm.defaults.retries + 1
    failed = next(line for line in log_lines() if line["event"] == "llm.call.failed")
    assert failed["error_code"] == "RB-LLM-003"


def test_structured_output_parsed_into_contract(fake_llm_config):
    _holder["model"] = FakeListChatModel(
        responses=['Here: {"title": "AUM", "summary": "S", "chart": {"type": "bar", "x": "segment", "y": ["aum"]}}']
    )
    spec = get_llm("visualizer").structured("s", "u", ReportSpec)
    assert isinstance(spec, ReportSpec)
    assert spec.chart.x == "segment"


def test_bad_structured_output_raises_schema_error(fake_llm_config):
    _holder["model"] = FakeListChatModel(responses=['{"title": "missing fields"}'] * 5)
    with pytest.raises(ReportBoxError) as error:
        get_llm("visualizer").structured("s", "u", ReportSpec)
    assert error.value.code == "RB-LLM-002"


def test_disabled_llm_raises(fake_llm_config, monkeypatch):
    monkeypatch.setenv("RB__LLM__ENABLED", "false")
    _holder["model"] = FlakyModel(0, "should not be called")
    with pytest.raises(ReportBoxError) as error:
        get_llm("interpreter", load_config()).run("s", "u")
    assert error.value.code == "RB-LLM-001"
    assert _holder["model"].calls == 0


def test_unregistered_provider_raises(config_dir, edit_yaml):
    def mutate(data):
        data["providers"]["unbuilt"] = {}
        data["defaults"]["provider"] = "unbuilt"

    edit_yaml(config_dir / "llm.yaml", mutate)
    with pytest.raises(ReportBoxError) as error:
        get_llm("interpreter").run("s", "u")
    assert error.value.code == "RB-LLM-004"


def test_missing_api_key_fails_fast_without_retries(config_dir, edit_yaml, monkeypatch):
    edit_yaml(config_dir / "llm.yaml", lambda data: data["providers"]["openai"].update({"api_key_env": "RB_TEST_NO_KEY"}))
    monkeypatch.delenv("RB_TEST_NO_KEY", raising=False)
    with pytest.raises(ReportBoxError) as error:
        get_llm("interpreter").run("s", "u")
    assert error.value.code == "RB-CFG-002"
