import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default)


OPENAI_API_KEY = env("OPENAI_API_KEY")
LLM_PROVIDER = env("LLM_PROVIDER", "openai").lower()
LLM_MODEL = env("LLM_MODEL", env("OPENAI_MODEL", "gpt-4o-mini"))
LLM_API_KEY = env("LLM_API_KEY", OPENAI_API_KEY)

DB_URL = env("DB_URL")
DB_DIALECT = env("DB_DIALECT", "postgresql")
DB_DRIVER = env("DB_DRIVER")
DB_CONFIG = {
    "host": env("DB_HOST", "localhost"),
    "port": int(env("DB_PORT", "5432")),
    "database": env("DB_NAME", "postgres"),
    "user": env("DB_USER", "postgres"),
    "password": env("DB_PASSWORD", "tiger"),
}
CHROMA_PATH = env("CHROMA_DB_PATH", str(ROOT / "vector_store"))
LLM_MODEL = env("OPENAI_MODEL", "gpt-4o-mini")
EMBEDDING_MODEL = env("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")
MCP_POSTGRES_URL = env("MCP_POSTGRES_URL")
MCP_POSTGRES_COMMAND = env("MCP_POSTGRES_COMMAND")
