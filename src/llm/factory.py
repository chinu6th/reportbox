"""Per-agent LLM clients (P1).

``get_llm("sql_generator")`` returns a client configured from ``config/llm.yaml``
(defaults + the agent's overrides + application/env overrides). Agents never
build models themselves. Every call is logged with agent, provider, model,
prompt id/version/hash, tokens, attempts and duration.
"""
from __future__ import annotations

import json
import time
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from ..config.schemas import LLMProfile, ProviderConfig
from ..observability.errors import LLM_BAD_OUTPUT, LLM_CALL_FAILED, LLM_DISABLED, ReportBoxError
from ..observability.events import Event
from ..observability.logging import log_event, prompt_logging_enabled
from .prompts import RenderedPrompt, render_prompt
from .providers import build_chat_model

T = TypeVar("T", bound=BaseModel)


class OutputSchemaError(ValueError):
    """The model answered, but not in the expected structure."""


def json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from model text."""
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise OutputSchemaError("LLM did not return a JSON object")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as error:
        raise OutputSchemaError(f"LLM returned invalid JSON: {error}") from error


def _text(message: Any) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):  # content blocks (e.g. Anthropic)
        content = "".join(
            block.get("text", "") if isinstance(block, dict) else str(block) for block in content
        )
    return str(content).strip()


def _usage(message: Any) -> dict[str, Any]:
    usage = getattr(message, "usage_metadata", None) or {}
    return {"tokens_in": usage.get("input_tokens"), "tokens_out": usage.get("output_tokens")}


def _schema_by_name(name: str) -> type[BaseModel]:
    from .. import contracts

    schema = getattr(contracts, name, None)
    if not (isinstance(schema, type) and issubclass(schema, BaseModel)):
        raise ReportBoxError(LLM_BAD_OUTPUT, f"Unknown output schema '{name}' in src/contracts.py")
    return schema


class LLMClient:
    def __init__(self, agent: str, profile: LLMProfile, provider_cfg: ProviderConfig, enabled: bool) -> None:
        self.agent = agent
        self.profile = profile
        self.provider_cfg = provider_cfg
        self.enabled = enabled
        self._model: Any = None

    @property
    def label(self) -> str:
        return f"{self.profile.provider}:{self.profile.model}"

    @property
    def model(self) -> Any:
        if self._model is None:
            self._model = build_chat_model(self.profile.provider, self.profile, self.provider_cfg)
        return self._model

    # ----------------------------------------------------------------- public API
    def run(self, system: str, user: str, *, prompt: RenderedPrompt | None = None) -> str:
        return self._invoke(system, user, None, prompt)

    def run_prompt(self, prompt_id: str, **variables: Any) -> str:
        rendered = render_prompt(prompt_id, **variables)
        return self._invoke(rendered.system, rendered.user, None, rendered)

    def structured(self, system: str, user: str, schema: type[T], *, prompt: RenderedPrompt | None = None) -> T:
        return self._invoke(system, user, schema, prompt)

    def structured_prompt(self, prompt_id: str, schema: type[T] | None = None, **variables: Any) -> T:
        rendered = render_prompt(prompt_id, **variables)
        if schema is None:
            if not rendered.output_schema:
                raise ReportBoxError(LLM_BAD_OUTPUT, f"Prompt '{prompt_id}' declares no output_schema")
            schema = _schema_by_name(rendered.output_schema)  # type: ignore[assignment]
        return self._invoke(rendered.system, rendered.user, schema, rendered)

    # ----------------------------------------------------------------- internals
    def _meta(self, prompt: RenderedPrompt | None) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "provider": self.profile.provider,
            "model": self.profile.model,
            "temperature": self.profile.temperature,
            "prompt_id": prompt.id if prompt else None,
            "prompt_version": prompt.version if prompt else None,
            "prompt_hash": prompt.sha256[:12] if prompt else None,
        }

    def _invoke(self, system: str, user: str, schema: type[T] | None, prompt: RenderedPrompt | None) -> Any:
        meta = self._meta(prompt)
        if not self.enabled:
            log_event(Event.LLM_CALL_FAILED, "LLM is disabled", outcome="fail", error_code=LLM_DISABLED, **meta)
            raise ReportBoxError(LLM_DISABLED, "LLM calls are disabled in this environment", agent=self.agent)

        from langchain_core.messages import HumanMessage, SystemMessage

        messages = [SystemMessage(content=system), HumanMessage(content=user)]
        attempts = self.profile.retries + 1
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            try:
                result, raw = self._call_once(messages, schema)
            except ReportBoxError:
                raise  # configuration problems are not retryable
            except Exception as error:  # provider, network or output-shape failure
                last_error = error
                elapsed = (time.perf_counter() - started) * 1000
                if attempt < attempts:
                    log_event(
                        Event.LLM_CALL_RETRY, f"{type(error).__name__}: {str(error)[:300]}",
                        outcome="warn", duration_ms=elapsed, attempt=attempt, **meta,
                    )
                    time.sleep(self.profile.retry_backoff_s * (2 ** (attempt - 1)))
                continue

            fields: dict[str, Any] = {**meta, **_usage(raw), "attempt": attempt}
            if prompt_logging_enabled():
                fields.update(prompt_system=system, prompt_user=user, response=_text(raw)[:4000])
            log_event(
                Event.LLM_CALL_COMPLETED, f"{self.agent} call completed",
                duration_ms=(time.perf_counter() - started) * 1000, **fields,
            )
            return result

        code = LLM_BAD_OUTPUT if isinstance(last_error, OutputSchemaError) else LLM_CALL_FAILED
        log_event(
            Event.LLM_CALL_FAILED, f"{type(last_error).__name__}: {str(last_error)[:300]}",
            outcome="fail", error_code=code, attempts=attempts, **meta,
        )
        raise ReportBoxError(code, f"{self.agent}: {last_error}", agent=self.agent, attempts=attempts)

    def _call_once(self, messages: list[Any], schema: type[T] | None) -> tuple[Any, Any]:
        model = self.model
        if schema is None:
            message = model.invoke(messages)
            return _text(message), message

        runnable = None
        with_structured = getattr(model, "with_structured_output", None)
        if with_structured is not None:
            try:
                runnable = with_structured(schema, include_raw=True)
            except NotImplementedError:
                runnable = None
        if runnable is not None:
            output = runnable.invoke(messages)
            if output.get("parsing_error") is not None or output.get("parsed") is None:
                raise OutputSchemaError(str(output.get("parsing_error") or "no parsed output"))
            parsed = output["parsed"]
            if not isinstance(parsed, schema):
                parsed = schema.model_validate(parsed)
            return parsed, output.get("raw")

        message = model.invoke(messages)  # fallback for models without structured output
        try:
            return schema.model_validate(json_object(_text(message))), message
        except ValidationError as error:
            raise OutputSchemaError(str(error)) from error


def get_llm(agent: str, config: Any = None) -> LLMClient:
    if config is None:
        from ..config import get_config

        config = get_config()
    profile = config.llm.for_agent(agent)
    return LLMClient(agent, profile, config.llm.providers[profile.provider], config.llm.enabled)
