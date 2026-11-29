"""Architecture rules that keep the product principles true (planner §2).

P1: no model or provider names in code.   P3: no prompt text in code.
P7: environment variables are read only by the config package.
LLM provider SDKs are imported only inside src/llm.
"""
import ast
import re
from pathlib import Path

from src.config import ROOT

SRC = ROOT / "src"
MODEL_NAME = re.compile(r"(gpt-\d|gpt-4o|\bo\d-mini|claude-\d|claude-(opus|sonnet|haiku)|gemini-\d|text-embedding-|llama\d)", re.I)
PROMPT_PHRASE = re.compile(r"\b(return only|return json|you are an? |respond with|as an ai)\b", re.I)
MAX_WORDS = 25
PROVIDER_SDK = re.compile(r"^\s*(from|import)\s+(langchain_openai|langchain_anthropic|langchain_google_genai|langchain_ollama|openai|anthropic)\b", re.M)
ENV_ACCESS = re.compile(r"\bos\.(getenv|environ)\b")


def _python_files() -> list[Path]:
    return [path for path in SRC.rglob("*.py") if "__pycache__" not in path.parts]


def _string_constants(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def test_no_model_names_in_code():
    hits = [
        f"{_relative(path)}:{line}: {text[:60]!r}"
        for path in _python_files()
        for line, text in _string_constants(path)
        if MODEL_NAME.search(text)
    ]
    assert hits == [], "Model names belong in config/llm.yaml:\n" + "\n".join(hits)


def test_no_prompt_text_in_code():
    hits = [
        f"{_relative(path)}:{line}: {text[:60]!r}"
        for path in _python_files()
        for line, text in _string_constants(path)
        if PROMPT_PHRASE.search(text) or len(text.split()) >= MAX_WORDS
    ]
    assert hits == [], "Prompt text belongs in prompts/<set>/*.yaml:\n" + "\n".join(hits)


def test_environment_is_read_only_by_config_package():
    hits = [
        _relative(path)
        for path in _python_files()
        if ENV_ACCESS.search(path.read_text(encoding="utf-8")) and (SRC / "config") not in path.parents
    ]
    assert hits == [], "Read settings through src.config instead of os.environ:\n" + "\n".join(hits)


def test_provider_sdks_only_in_llm_package():
    hits = [
        _relative(path)
        for path in _python_files()
        if PROVIDER_SDK.search(path.read_text(encoding="utf-8")) and (SRC / "llm") not in path.parents
    ]
    assert hits == [], "LLM provider SDKs may only be imported in src/llm:\n" + "\n".join(hits)
