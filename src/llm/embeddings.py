"""Embedding providers (P1). Configured by ``embeddings:`` in config/llm.yaml.

Used by the offline index builder and by the retriever to embed the user's query.
New providers are added with ``register_embedder``.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Protocol

from ..config.schemas import ProviderConfig
from ..observability import Event, ReportBoxError, log_event
from ..observability.errors import LLM_CALL_FAILED, LLM_DISABLED, LLM_PROVIDER_UNSUPPORTED

BATCH_SIZE = 96


class Embedder(Protocol):
    provider: str
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


EmbedderBuilder = Callable[[str, str, ProviderConfig], Embedder]
_BUILDERS: dict[str, EmbedderBuilder] = {}


def register_embedder(name: str, builder: EmbedderBuilder) -> None:
    _BUILDERS[name] = builder


class _OpenAIEmbedder:
    def __init__(self, provider: str, model: str, cfg: ProviderConfig, azure: bool = False) -> None:
        try:
            from openai import AzureOpenAI, OpenAI
        except ImportError as error:
            raise ReportBoxError(LLM_PROVIDER_UNSUPPORTED, "Embeddings need the openai package") from error
        self.provider = provider
        self.model = model
        if azure:
            self._client = AzureOpenAI(api_key=cfg.api_key(provider), azure_endpoint=cfg.endpoint,
                                       api_version=cfg.api_version, timeout=60, max_retries=2)
            self._model_arg = cfg.deployment or model
        else:
            self._client = OpenAI(api_key=cfg.api_key(provider), base_url=cfg.base_url, timeout=60, max_retries=2)
            self._model_arg = model

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            response = self._client.embeddings.create(model=self._model_arg, input=texts[start:start + BATCH_SIZE])
            vectors.extend(item.embedding for item in response.data)
        return vectors


register_embedder("openai", lambda provider, model, cfg: _OpenAIEmbedder(provider, model, cfg))
register_embedder("azure_openai", lambda provider, model, cfg: _OpenAIEmbedder(provider, model, cfg, azure=True))


class LoggedEmbedder:
    """Wraps any embedder with logging and coded errors."""

    def __init__(self, inner: Embedder) -> None:
        self.inner = inner
        self.provider = inner.provider
        self.model = inner.model

    def embed(self, texts: list[str]) -> list[list[float]]:
        started = time.perf_counter()
        try:
            vectors = self.inner.embed(texts)
        except ReportBoxError:
            raise
        except Exception as error:
            log_event(Event.LLM_CALL_FAILED, f"{type(error).__name__}: {str(error)[:300]}", outcome="fail",
                      error_code=LLM_CALL_FAILED, agent="embeddings", provider=self.provider, model=self.model)
            raise ReportBoxError(LLM_CALL_FAILED, f"Embedding call failed: {error}", provider=self.provider) from None
        log_event(Event.LLM_CALL_COMPLETED, f"embedded {len(texts)} texts",
                  duration_ms=(time.perf_counter() - started) * 1000, agent="embeddings",
                  provider=self.provider, model=self.model, count=len(texts))
        return vectors


def get_embedder(config: Any = None) -> LoggedEmbedder:
    if config is None:
        from ..config import get_config

        config = get_config()
    if not config.llm.enabled:
        raise ReportBoxError(LLM_DISABLED, "Embeddings are disabled in this environment")
    settings = config.llm.embeddings
    builder = _BUILDERS.get(settings.provider)
    if builder is None:
        raise ReportBoxError(LLM_PROVIDER_UNSUPPORTED, f"No embedder registered for provider '{settings.provider}'",
                             available=sorted(_BUILDERS))
    return LoggedEmbedder(builder(settings.provider, settings.model, config.llm.providers[settings.provider]))
