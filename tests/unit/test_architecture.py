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
SQL_TEXT = re.compile(r"^\s*(SELECT|WITH)\s", re.I)  # adapter catalog queries are SQL, not prompts
PROVIDER_SDK = re.compile(r"^\s*(from|import)\s+(langchain_openai|langchain_anthropic|langchain_google_genai|langchain_ollama|openai|anthropic)\b", re.M)
ENV_ACCESS = re.compile(r"\bos\.(getenv|environ)\b")
DB_DRIVER = re.compile(r"^\s*(from|import)\s+(psycopg|psycopg2|sqlalchemy|pyodbc|pymysql|oracledb|sqlite3|mysql)\b", re.M)
MCP_SDK = re.compile(r"^\s*(from|import)\s+mcp\b", re.M)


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
        if PROMPT_PHRASE.search(text) or (len(text.split()) >= MAX_WORDS and not SQL_TEXT.match(text))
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


def test_database_drivers_only_in_adapters():
    hits = [
        _relative(path)
        for path in _python_files()
        if DB_DRIVER.search(path.read_text(encoding="utf-8")) and (SRC / "db" / "adapters") not in path.parents
    ]
    assert hits == [], "Database drivers may only be imported in src/db/adapters (P2):\n" + "\n".join(hits)


def test_mcp_sdk_only_at_the_boundary():
    allowed = {SRC / "db" / "mcp_client.py"}
    hits = [
        _relative(path)
        for path in _python_files()
        if MCP_SDK.search(path.read_text(encoding="utf-8"))
        and path not in allowed and (SRC / "mcp_server") not in path.parents
    ]
    assert hits == [], "The MCP SDK belongs in src/mcp_server and src/db/mcp_client.py:\n" + "\n".join(hits)


INDEX_WRITE = re.compile(r"(create_collection|get_or_create_collection|delete_collection)\(|\bcollection\.(add|upsert|update|delete|modify)\(")


def test_only_the_offline_builder_writes_the_index():
    allowed = SRC / "rag" / "build_index.py"
    hits = [
        _relative(path)
        for path in _python_files()
        if INDEX_WRITE.search(path.read_text(encoding="utf-8")) and path != allowed
    ]
    assert hits == [], "Only src/rag/build_index.py may write to the vector store (P4):\n" + "\n".join(hits)


def _imported_modules(path: Path) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            modules.add(base)
            modules |= {f"{base}.{alias.name}" if base else alias.name for alias in node.names}
    return modules


def test_nothing_imports_the_offline_builder():
    hits = [
        _relative(path)
        for path in _python_files()
        if path.name != "build_index.py" and any(m.endswith("build_index") for m in _imported_modules(path))
    ]
    assert hits == [], "The running app must not import the index builder (P4):\n" + "\n".join(hits)


LLM_SIDE = ("llm", "rag", "agents", "workflow")
LLM_PACKAGES = ("langchain", "langgraph", "openai", "anthropic", "chromadb", "tiktoken")


def test_reporting_has_no_llm_side_imports():
    """Charts, verification and exports must be reusable by the PROD runtime, which has no LLM (Phase 6)."""
    hits = []
    for path in (SRC / "reporting").rglob("*.py"):
        for module in _imported_modules(path):
            parts = module.split(".")  # relative imports appear without their dots ("..llm" -> "llm")
            if parts[0] == "src":
                parts = parts[1:]
            if parts and (parts[0] in LLM_SIDE or parts[0] in LLM_PACKAGES):
                hits.append(f"{_relative(path)}: {module}")
    assert hits == [], "src/reporting must not import LLM, RAG, agent or workflow code:\n" + "\n".join(hits)
