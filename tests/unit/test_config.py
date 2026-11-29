"""Configuration loading, overrides and validation (P1, P2, P7)."""
import pytest

from src.config import get_config, load_config, secret_status
from src.observability import ConfigError


def test_repo_config_loads_and_points_to_postgres():
    config = get_config()
    assert config.app.app_id == "private_banking"
    database = config.database()
    assert database.adapter == "postgresql"
    assert database.schemas == ["public"]


def test_agent_override_is_merged_over_defaults():
    config = get_config()
    defaults = config.llm.defaults
    generator = config.llm.for_agent("sql_generator")
    interpreter = config.llm.for_agent("interpreter")
    assert generator.temperature == 0.4
    assert generator.model == defaults.model
    assert interpreter.temperature == defaults.temperature


def test_unknown_agent_has_clear_error():
    with pytest.raises(ConfigError) as error:
        get_config().llm.for_agent("unknown_agent")
    assert error.value.code == "RB-CFG-005"


def test_environment_override_wins(monkeypatch):
    monkeypatch.setenv("RB__LLM__AGENTS__SQL_GENERATOR__MODEL", "override-model")
    monkeypatch.setenv("RB__SETTINGS__RAG__TOP_K", "5")
    config = load_config()
    assert config.llm.for_agent("sql_generator").model == "override-model"
    assert config.llm.for_agent("interpreter").model != "override-model"
    assert config.settings.rag.top_k == 5


def test_app_profile_can_override_llm(config_dir, edit_yaml):
    edit_yaml(
        config_dir / "apps" / "private_banking.yaml",
        lambda data: data.update({"llm": {"defaults": {"model": "app-model"}}}),
    )
    config = load_config()
    assert config.llm.for_agent("interpreter").model == "app-model"
    assert config.llm.for_agent("sql_generator").temperature == 0.4


def test_invalid_value_names_file_and_key(config_dir, edit_yaml):
    edit_yaml(config_dir / "settings.yaml", lambda data: data["logging"].update({"level": "LOUD"}))
    with pytest.raises(ConfigError) as error:
        load_config()
    assert error.value.code == "RB-CFG-001"
    assert "config/settings.yaml" in error.value.message
    assert "logging.level" in error.value.message


def test_unknown_key_is_rejected(config_dir, edit_yaml):
    edit_yaml(config_dir / "llm.yaml", lambda data: data["defaults"].update({"temprature": 0.1}))
    with pytest.raises(ConfigError) as error:
        load_config()
    assert "temprature" in error.value.message


def test_undeclared_provider_is_rejected(config_dir, edit_yaml):
    edit_yaml(config_dir / "llm.yaml", lambda data: data["agents"].update({"visualizer": {"provider": "nowhere"}}))
    with pytest.raises(ConfigError) as error:
        load_config()
    assert "nowhere" in error.value.message


def test_prod_requires_llm_disabled(monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__ENVIRONMENT", "prod")
    with pytest.raises(ConfigError) as error:
        load_config()
    assert "llm.enabled must be false" in error.value.message

    monkeypatch.setenv("RB__LLM__ENABLED", "false")
    assert load_config().llm.enabled is False


def test_missing_application_profile(monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__ACTIVE_APP", "no_such_app")
    with pytest.raises(ConfigError) as error:
        load_config()
    assert error.value.code == "RB-CFG-004"
    assert "private_banking" in error.value.message


def test_app_must_reference_existing_database_profile(config_dir, edit_yaml):
    edit_yaml(config_dir / "apps" / "private_banking.yaml", lambda data: data.update({"database_profile": "nope"}))
    with pytest.raises(ConfigError) as error:
        load_config()
    assert "nope" in error.value.message


def test_bad_environment_override_format(monkeypatch):
    monkeypatch.setenv("RB__FOO", "1")
    with pytest.raises(ConfigError):
        load_config()


def test_database_password_comes_from_named_variable(config_dir, edit_yaml, monkeypatch):
    edit_yaml(config_dir / "databases.yaml", lambda data: data["pb_postgres"].update({"password_env": "RB_TEST_PW"}))
    monkeypatch.delenv("RB_TEST_PW", raising=False)
    profile = load_config().database()
    with pytest.raises(ConfigError) as error:
        profile.password()
    assert error.value.code == "RB-CFG-002"
    monkeypatch.setenv("RB_TEST_PW", "secret-value")
    assert profile.password() == "secret-value"


def test_secret_status_never_returns_values(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-value")
    status = secret_status(load_config())
    assert status["OPENAI_API_KEY"] is True
    assert all(isinstance(value, bool) for value in status.values())


def test_show_config_tool_hides_secrets(capsys, monkeypatch):
    from src.tools.show_config import main

    monkeypatch.setenv("OPENAI_API_KEY", "sk-do-not-print")
    assert main([]) == 0
    output = capsys.readouterr().out
    assert "sk-do-not-print" not in output
    assert "sql_generator:" in output
    assert "interpreter.parse@" in output
