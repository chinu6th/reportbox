"""LLM access for DEV/UAT (P1, P3). The PROD runtime must never import this package."""
from .embeddings import Embedder, get_embedder, register_embedder
from .factory import LLMClient, OutputSchemaError, get_llm, json_object
from .prompts import PromptRegistry, RenderedPrompt, get_prompt_registry, render_prompt, reset_prompt_registry
from .providers import register_provider

__all__ = [
    "Embedder", "get_embedder", "register_embedder", "LLMClient", "OutputSchemaError", "PromptRegistry", "RenderedPrompt", "get_llm",
    "get_prompt_registry", "json_object", "register_provider", "render_prompt",
    "reset_prompt_registry",
]
