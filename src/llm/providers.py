"""LLM provider builders (P1).

Each builder turns an ``LLMProfile`` plus its ``ProviderConfig`` into a LangChain
chat model. SDK packages are imported lazily, so only the provider selected in
config must be installed. New providers are added with ``register_provider``.
"""
from __future__ import annotations

from typing import Any, Callable

from ..config.schemas import LLMProfile, ProviderConfig
from ..observability.errors import LLM_PROVIDER_UNSUPPORTED, ReportBoxError

Builder = Callable[[str, LLMProfile, ProviderConfig], Any]
_BUILDERS: dict[str, Builder] = {}


def register_provider(name: str, builder: Builder) -> None:
    _BUILDERS[name] = builder


def build_chat_model(provider: str, profile: LLMProfile, cfg: ProviderConfig) -> Any:
    builder = _BUILDERS.get(provider)
    if builder is None:
        raise ReportBoxError(
            LLM_PROVIDER_UNSUPPORTED,
            f"No builder registered for LLM provider '{provider}'",
            provider=provider,
            available=sorted(_BUILDERS),
        )
    return builder(provider, profile, cfg)


def _missing_package(provider: str, package: str) -> ReportBoxError:
    return ReportBoxError(
        LLM_PROVIDER_UNSUPPORTED,
        f"Provider '{provider}' needs the package {package}; install it with pip",
        provider=provider,
        package=package,
    )


def _openai(provider: str, profile: LLMProfile, cfg: ProviderConfig) -> Any:
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as error:
        raise _missing_package(provider, "langchain-openai") from error
    return ChatOpenAI(
        model=profile.model,
        api_key=cfg.api_key(provider),
        base_url=cfg.base_url,
        temperature=profile.temperature,
        max_tokens=profile.max_tokens,
        timeout=profile.timeout_s,
        max_retries=0,  # retries are handled (and logged) by LLMClient
    )


def _azure_openai(provider: str, profile: LLMProfile, cfg: ProviderConfig) -> Any:
    try:
        from langchain_openai import AzureChatOpenAI
    except ImportError as error:
        raise _missing_package(provider, "langchain-openai") from error
    return AzureChatOpenAI(
        azure_deployment=cfg.deployment or profile.model,
        azure_endpoint=cfg.endpoint,
        api_version=cfg.api_version,
        api_key=cfg.api_key(provider),
        temperature=profile.temperature,
        max_tokens=profile.max_tokens,
        timeout=profile.timeout_s,
        max_retries=0,
    )


def _anthropic(provider: str, profile: LLMProfile, cfg: ProviderConfig) -> Any:
    try:
        from langchain_anthropic import ChatAnthropic
    except ImportError as error:
        raise _missing_package(provider, "langchain-anthropic") from error
    return ChatAnthropic(
        model=profile.model,
        api_key=cfg.api_key(provider),
        temperature=profile.temperature,
        max_tokens=profile.max_tokens,
        timeout=profile.timeout_s,
        max_retries=0,
    )


def _google(provider: str, profile: LLMProfile, cfg: ProviderConfig) -> Any:
    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
    except ImportError as error:
        raise _missing_package(provider, "langchain-google-genai") from error
    return ChatGoogleGenerativeAI(
        model=profile.model,
        google_api_key=cfg.api_key(provider),
        temperature=profile.temperature,
        max_output_tokens=profile.max_tokens,
        timeout=profile.timeout_s,
        max_retries=0,
    )


def _ollama(provider: str, profile: LLMProfile, cfg: ProviderConfig) -> Any:
    try:
        from langchain_ollama import ChatOllama
    except ImportError as error:
        raise _missing_package(provider, "langchain-ollama") from error
    return ChatOllama(
        model=profile.model,
        base_url=cfg.base_url,
        temperature=profile.temperature,
        num_predict=profile.max_tokens,
        client_kwargs={"timeout": profile.timeout_s},
    )


register_provider("openai", _openai)
register_provider("azure_openai", _azure_openai)
register_provider("anthropic", _anthropic)
register_provider("google", _google)
register_provider("ollama", _ollama)
