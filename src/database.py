import re
from hashlib import sha256
from pathlib import Path
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from .config import DB_CONFIG, DB_DIALECT, DB_DRIVER, DB_URL
from .mcp import mcp

FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|CALL|EXEC|EXECUTE|MERGE)\b",
    re.IGNORECASE,
)
MULTI_STATEMENT = re.compile(r";")
SELECT_INTO = re.compile(r"\bINTO\b", re.IGNORECASE)
FUNCTION_ALLOWLIST = re.compile(r"\b(pg_sleep|dblink|lo_import|lo_export|set_config)\s*\(", re.IGNORECASE)


def validate_readonly_sql(sql: str) -> None:
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL is required")
    cleaned = sql.strip()
    if cleaned.startswith("--") or cleaned.startswith("/*"):
        raise ValueError("SQL comments are not allowed at the statement boundary")
    cleaned = cleaned.rstrip(";").strip()
    if not re.match(r"(?is)^\s*(SELECT|WITH)\b", cleaned):
        raise ValueError("Only SELECT or WITH queries are allowed")
    if MULTI_STATEMENT.search(cleaned):
        raise ValueError("Multiple SQL statements are forbidden")
    if FORBIDDEN.search(cleaned):
        raise ValueError("Write and DDL operations are forbidden")
    if re.match(r"(?is)^SELECT\b", cleaned) and SELECT_INTO.search(cleaned):
        raise ValueError("SELECT INTO is forbidden")
    if FUNCTION_ALLOWLIST.search(cleaned):
        raise ValueError("Disallowed database function")
    if re.search(r"--|/\*|\*/", cleaned):
        raise ValueError("SQL comments are forbidden")


def sql_hash(sql: str) -> str:
    validate_readonly_sql(sql)
    return sha256(sql.strip().encode("utf-8")).hexdigest()


def append_audit(event: dict[str, Any]) -> None:
    root = Path(__file__).resolve().parents[1]
    audit_path = root / "audit" / "audit_log.json"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[Any] = []
    if audit_path.exists():
        try:
            existing = json.loads(audit_path.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except json.JSONDecodeError:
            existing = []
    record = dict(event)
    record["timestamp"] = datetime.now(timezone.utc).isoformat()
    existing.append(record)
    audit_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")


class Database:
    def __init__(self) -> None:
        self.engine: Engine | None = None

    def build_url(self) -> str:
        if DB_URL:
            return DB_URL
        dialect = DB_DIALECT.lower()
        driver = DB_DRIVER or {
            "postgresql": "psycopg",
            "mysql": "pymysql",
            "mssql": "pyodbc",
            "oracle": "oracledb",
            "sqlite": "sqlite",
        }.get(dialect)
        if dialect == "sqlite":
            database = DB_CONFIG["database"]
            return f"sqlite:///{database}"
        if not driver:
            raise RuntimeError(f"Unsupported database dialect: {dialect}")
        user = quote_plus(str(DB_CONFIG["user"]))
        password = quote_plus(str(DB_CONFIG["password"]))
        host = DB_CONFIG["host"]
        port = DB_CONFIG["port"]
        database = quote_plus(str(DB_CONFIG["database"]))
        return f"{dialect}+{driver}://{user}:{password}@{host}:{port}/{database}"

    def connect(self) -> Engine:
        if self.engine is None:
            self.engine = create_engine(self.build_url(), poolclass=NullPool)
        return self.engine

    def execute(self, sql: str, limit: int = 1000) -> list[dict[str, Any]]:
        validate_readonly_sql(sql)
        sql = sql.strip().rstrip(";")
        if not re.search(r"(?is)\b(LIMIT|FETCH|TOP)\b", sql):
            dialect = DB_DIALECT.lower()
            if dialect.startswith("postgres") or dialect in {"mysql", "sqlite"}:
                sql = f"{sql}\nLIMIT {limit}"
            elif dialect.startswith("mssql"):
                if re.match(r"(?is)^SELECT\b", sql):
                    sql = re.sub(r"(?is)^SELECT\b", f"SELECT TOP {limit}", sql, count=1)
            elif dialect.startswith("oracle"):
                sql = f"{sql}\nFETCH FIRST {limit} ROWS ONLY"

        if mcp.available() and DB_DIALECT.lower().startswith("postgres"):
            result = mcp.call_tool("execute_sql", {"sql": sql})
            if isinstance(result, dict):
                rows = result.get("rows")
                if isinstance(rows, list):
                    return rows
            text = result.get("content", []) if isinstance(result, dict) else []
            if text:
                for item in text:
                    if item.get("type") == "text":
                        return pd.read_json(item["text"], orient="records").to_dict("records")
            raise RuntimeError("PostgreSQL MCP server returned no SQL rows")

        try:
            with self.connect().connect() as connection:
                result = connection.execute(text(sql))
                if result.returns_rows:
                    columns = list(result.keys())
                    return [dict(zip(columns, row)) for row in result.fetchall()]
                return []
        except SQLAlchemyError as error:
            raise RuntimeError(f"Database query failed: {error}") from error

    def schema(self) -> str:
        from sqlalchemy import inspect

        inspector = inspect(self.connect())
        lines = []
        for table in inspector.get_table_names():
            columns = [
                f"{column['name']} ({column['type']})"
                for column in inspector.get_columns(table)
            ]
            lines.append(f"{table}: " + ", ".join(columns))
        return "\n".join(lines)


database = Database()
