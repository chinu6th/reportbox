"""Versioned prompt templates (P3).

Prompts live in ``prompts/<set>/<prompt id>.yaml``. Lookup order is the
application's ``prompt_set`` folder first, then ``prompts/default``. Templates
use Jinja2 with ``StrictUndefined``: a missing variable is an error, never a blank.

Prompt file format::

    id: sql_generator.draft          # must equal the file name (without .yaml)
    version: 1.0.0                   # bump on every change
    description: ...
    variables: [app_name, dialect]   # every variable the template uses; "domain" (the application's
                                     # vocabulary, src/config/vocabulary.py) is filled in automatically
    output_schema: SQLCandidate      # optional: a model name in src/contracts.py
    system: |
      ...
    user: |
      ...
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined, TemplateError, UndefinedError, meta
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..observability.errors import PROMPT_INVALID, PROMPT_NOT_FOUND, PROMPT_VARIABLE_MISSING, ReportBoxError
from ..observability.events import Event
from ..observability.logging import log_event

DEFAULT_SET = "default"


class PromptTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    description: str = ""
    variables: list[str] = Field(default_factory=list)
    output_schema: str | None = None
    system: str
    user: str


@dataclass(frozen=True)
class LoadedPrompt:
    template: PromptTemplate
    prompt_set: str
    path: Path
    sha256: str


@dataclass(frozen=True)
class RenderedPrompt:
    id: str
    version: str
    sha256: str
    prompt_set: str
    system: str
    user: str
    output_schema: str | None

    @property
    def label(self) -> str:
        return f"{self.id}@{self.version}"


def _to_json(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, default=str, ensure_ascii=False)


def _environment() -> Environment:
    env = Environment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=False)
    env.filters["to_json"] = _to_json
    return env


class PromptRegistry:
    def __init__(self, prompts_dir: Path, prompt_set: str = DEFAULT_SET) -> None:
        self.prompts_dir = prompts_dir
        self.prompt_set = prompt_set
        self._env = _environment()
        self._prompts: dict[str, LoadedPrompt] = {}
        self._load(DEFAULT_SET, required=True)
        if prompt_set != DEFAULT_SET:
            self._load(prompt_set, required=True)

    def _load(self, set_name: str, required: bool) -> None:
        directory = self.prompts_dir / set_name
        if not directory.is_dir():
            if required:
                raise ReportBoxError(
                    PROMPT_INVALID, f"Prompt set folder not found: {directory}", prompt_set=set_name
                )
            return
        for path in sorted(directory.glob("*.yaml")):
            self._prompts[path.stem] = self._parse(path, set_name)

    def _parse(self, path: Path, set_name: str) -> LoadedPrompt:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            template = PromptTemplate(**data)
        except (yaml.YAMLError, ValidationError, TypeError) as error:
            raise ReportBoxError(PROMPT_INVALID, f"{path}: {error}", file=str(path)) from None
        if template.id != path.stem:
            raise ReportBoxError(
                PROMPT_INVALID, f"{path}: id '{template.id}' must match the file name", file=str(path)
            )
        used: set[str] = set()
        for part in (template.system, template.user):
            try:
                used |= meta.find_undeclared_variables(self._env.parse(part))
            except TemplateError as error:
                raise ReportBoxError(PROMPT_INVALID, f"{path}: template error: {error}", file=str(path)) from None
        undeclared = sorted(used - set(template.variables))
        if undeclared:
            raise ReportBoxError(
                PROMPT_INVALID, f"{path}: uses undeclared variables {undeclared}", file=str(path)
            )
        digest = hashlib.sha256(
            f"{template.id}\n{template.version}\n{template.system}\n{template.user}".encode("utf-8")
        ).hexdigest()
        return LoadedPrompt(template, set_name, path, digest)

    def ids(self) -> list[str]:
        return sorted(self._prompts)

    def versions(self) -> dict[str, str]:
        return {pid: p.template.version for pid, p in sorted(self._prompts.items())}

    def get(self, prompt_id: str) -> LoadedPrompt:
        try:
            return self._prompts[prompt_id]
        except KeyError:
            raise ReportBoxError(
                PROMPT_NOT_FOUND,
                f"Prompt '{prompt_id}' not found in sets {[self.prompt_set, DEFAULT_SET]}",
                prompt_id=prompt_id,
            ) from None

    def render(self, prompt_id: str, **variables: Any) -> RenderedPrompt:
        loaded = self.get(prompt_id)
        template = loaded.template
        if "domain" in template.variables and "domain" not in variables:
            # the application's own terms (glossary + policy), so prompt examples are never hard-coded
            from ..config.vocabulary import domain_vocabulary

            variables["domain"] = domain_vocabulary()
        missing = sorted(set(template.variables) - set(variables))
        if missing:
            raise ReportBoxError(
                PROMPT_VARIABLE_MISSING,
                f"Prompt '{prompt_id}' needs variables {missing}",
                prompt_id=prompt_id,
                missing=missing,
            )
        try:
            system = self._env.from_string(template.system).render(**variables).strip()
            user = self._env.from_string(template.user).render(**variables).strip()
        except UndefinedError as error:
            raise ReportBoxError(
                PROMPT_VARIABLE_MISSING, f"Prompt '{prompt_id}': {error}", prompt_id=prompt_id
            ) from None
        return RenderedPrompt(
            id=template.id,
            version=template.version,
            sha256=loaded.sha256,
            prompt_set=loaded.prompt_set,
            system=system,
            user=user,
            output_schema=template.output_schema,
        )


@lru_cache(maxsize=8)
def _registry(prompts_dir: str, prompt_set: str) -> PromptRegistry:
    registry = PromptRegistry(Path(prompts_dir), prompt_set)
    overrides = [pid for pid, p in registry._prompts.items() if p.prompt_set != DEFAULT_SET]
    log_event(
        Event.PROMPTS_LOADED,
        f"Loaded {len(registry.ids())} prompts",
        prompt_set=prompt_set,
        count=len(registry.ids()),
        overrides=overrides,
        versions=registry.versions(),
    )
    return registry


def get_prompt_registry(config: Any = None) -> PromptRegistry:
    if config is None:
        from ..config import get_config

        config = get_config()
    return _registry(str(config.path(config.settings.paths.prompts_dir)), config.app.prompt_set)


def reset_prompt_registry() -> None:
    _registry.cache_clear()


def render_prompt(prompt_id: str, **variables: Any) -> RenderedPrompt:
    return get_prompt_registry().render(prompt_id, **variables)
