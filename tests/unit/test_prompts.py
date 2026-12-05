"""Versioned, parameterized prompt templates (P3)."""
from pathlib import Path

import pytest
import yaml

from src import contracts
from src.llm.prompts import PromptRegistry, get_prompt_registry
from src.observability import ReportBoxError


def _write(directory: Path, prompt_id: str, **fields) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    data = {"id": prompt_id, "version": "1.0.0", "variables": [], "system": "sys", "user": "usr"}
    data.update(fields)
    (directory / f"{prompt_id}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def test_repo_prompts_load_and_render():
    registry = get_prompt_registry()
    assert registry.ids(), "no prompts found"
    for prompt_id in registry.ids():
        template = registry.get(prompt_id).template
        # "domain" is filled in from the application's glossary when the caller does not pass it
        rendered = registry.render(prompt_id, **{name: f"<{name}>" for name in template.variables if name != "domain"})
        assert rendered.system and rendered.user
        assert rendered.version == template.version


def test_repo_output_schemas_exist_in_contracts():
    registry = get_prompt_registry()
    for prompt_id in registry.ids():
        schema = registry.get(prompt_id).template.output_schema
        if schema:
            assert hasattr(contracts, schema), f"{prompt_id}: unknown output_schema {schema}"


def test_missing_variable_raises():
    with pytest.raises(ReportBoxError) as error:
        get_prompt_registry().render("sql_judge.score", requirement={}, context="C")
    assert error.value.code == "RB-PROMPT-002"
    assert "candidates" in error.value.message


def test_unknown_prompt_raises():
    with pytest.raises(ReportBoxError) as error:
        get_prompt_registry().render("no.such_prompt")
    assert error.value.code == "RB-PROMPT-001"


def test_variables_are_rendered_and_json_filter_works():
    rendered = get_prompt_registry().render(
        "sql_generator.repair", dialect="postgresql", requirement={"objective": "AUM"}, context="CTX",
        sql="SELECT 1", errors=["RB-SQL-007"],
    )
    assert "postgresql" in rendered.system
    assert '{"objective": "AUM"}' in rendered.user
    assert rendered.label == "sql_generator.repair@1.3.0"


def test_application_prompt_set_overrides_default(tmp_path):
    _write(tmp_path / "default", "demo.ask", version="1.0.0", system="default text")
    _write(tmp_path / "default", "demo.other", system="kept")
    _write(tmp_path / "bank", "demo.ask", version="2.0.0", system="bank text")
    registry = PromptRegistry(tmp_path, "bank")
    assert registry.render("demo.ask").system == "bank text"
    assert registry.render("demo.ask").version == "2.0.0"
    assert registry.render("demo.ask").prompt_set == "bank"
    assert registry.render("demo.other").system == "kept"


def test_missing_prompt_set_folder_is_an_error(tmp_path):
    _write(tmp_path / "default", "demo.ask")
    with pytest.raises(ReportBoxError) as error:
        PromptRegistry(tmp_path, "missing_set")
    assert error.value.code == "RB-PROMPT-003"


def test_template_using_undeclared_variable_is_rejected(tmp_path):
    _write(tmp_path / "default", "demo.ask", variables=["a"], user="{{ a }} {{ b }}")
    with pytest.raises(ReportBoxError) as error:
        PromptRegistry(tmp_path)
    assert error.value.code == "RB-PROMPT-003"
    assert "'b'" in error.value.message


def test_id_must_match_file_name(tmp_path):
    directory = tmp_path / "default"
    _write(directory, "demo.ask")
    (directory / "demo.ask.yaml").rename(directory / "demo.renamed.yaml")
    with pytest.raises(ReportBoxError) as error:
        PromptRegistry(tmp_path)
    assert error.value.code == "RB-PROMPT-003"


def test_hash_changes_with_version(tmp_path):
    _write(tmp_path / "a" / "default", "demo.ask", version="1.0.0")
    _write(tmp_path / "b" / "default", "demo.ask", version="1.0.1")
    first = PromptRegistry(tmp_path / "a").render("demo.ask").sha256
    second = PromptRegistry(tmp_path / "b").render("demo.ask").sha256
    assert first != second
