from typing import Any

from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

from .config import LLM_API_KEY, LLM_MODEL, LLM_PROVIDER, env


def create_chat_model():
    if LLM_PROVIDER in {"openai", "azure_openai"}:
        from langchain_openai import AzureChatOpenAI, ChatOpenAI

        if LLM_PROVIDER == "azure_openai":
            return AzureChatOpenAI(
                azure_deployment=env("AZURE_OPENAI_DEPLOYMENT"),
                azure_endpoint=env("AZURE_OPENAI_ENDPOINT"),
                api_key=LLM_API_KEY,
                api_version=env("AZURE_OPENAI_API_VERSION", "2024-02-01"),
                model=LLM_MODEL,
                temperature=0,
            )
        if not LLM_API_KEY:
            raise RuntimeError("LLM_API_KEY or OPENAI_API_KEY is required")
        return ChatOpenAI(model=LLM_MODEL, api_key=LLM_API_KEY, temperature=0)

    if LLM_PROVIDER == "anthropic":
        from langchain_anthropic import ChatAnthropic

        if not LLM_API_KEY:
            raise RuntimeError("LLM_API_KEY is required for Anthropic")
        return ChatAnthropic(model=LLM_MODEL, api_key=LLM_API_KEY, temperature=0)

    if LLM_PROVIDER in {"google", "gemini"}:
        from langchain_google_genai import ChatGoogleGenerativeAI

        if not LLM_API_KEY:
            raise RuntimeError("LLM_API_KEY is required for Google Gemini")
        return ChatGoogleGenerativeAI(
            model=LLM_MODEL,
            google_api_key=LLM_API_KEY,
            temperature=0,
        )

    if LLM_PROVIDER in {"ollama", "local"}:
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=LLM_MODEL,
            base_url=env("OLLAMA_BASE_URL", "http://localhost:11434"),
            temperature=0,
        )

    raise RuntimeError(
        f"Unsupported LLM provider '{LLM_PROVIDER}'. "
        "Use openai, azure_openai, anthropic, google, or ollama."
    )


class LLM:
    def __init__(self) -> None:
        self.model = create_chat_model()

    def run(self, system: str, user: str) -> str:
        response = self.model.invoke(
            [("system", system), HumanMessage(content=user)]
        )
        return str(response.content).strip()


def json_object(text: str) -> dict[str, Any]:
    import json

    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("LLM did not return a JSON object")
    return json.loads(text[start:end + 1])
