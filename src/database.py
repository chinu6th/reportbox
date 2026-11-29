"""Prototype database access.

Phase 1: reads its connection from the application's database profile
(config/databases.yaml) instead of environment variables. Phase 2 replaces this
module with the adapter interface (src/db/adapters) and the sqlglot validator.
"""
import re
from hashlib import sha256
from typing import Any
from urllib.parse import quote_plus

import pandas as pd
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from .config import DatabaseProfile, get_config
from .mcp import mcp
from .observability.errors import CFG_ADAPTER_UNAVAILABLE, ReportBoxError

FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|CALL|EXEC|EXECUTE|MERGE)\b",
    re.IGNORECASE,
)
MULTI_STATEMENT = re.compile(r";")
SELECT_INTO = re.compile(r"\bINTO\b", re.IGNORECASE)
FUNCTION_DENYLIST = re.compile(r"\b(pg_sleep|dblink|lo_import|lo_export|set_config)\s*\(", re.IGNORECASE)
SQLALCHEMY_DRIVERS = {"postgresql": "postgresql+psycopg"}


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
    if FUNCTION_DENYLIST.search(cleaned):
        raise ValueError("Disallowed database function")
    if re.search(r"--|/\*|\*/", cleaned):
        raise ValueError("SQL comments are forbidden")


def sql_hash(sql: str) -> str:
    validate_readonly_sql(sql)
    return sha256(sql.strip().encode("utf-8")).hexdigest()


class Database:
    def __init__(self, profile: DatabaseProfile | None = None) -> None:
        self._profile = profile
        self.engine: Engine | None = None

    @property
    def profile(self) -> DatabaseProfile:
        if self._profile is None:
            self._profile = get_config().database()
        return self._profile

    @property
    def dialect(self) -> str:
        return self.profile.adapter

    def build_url(self) -> str:
        profile = self.profile
        driver = SQLALCHEMY_DRIVERS.get(profile.adapter)
        if driver is None:
            raise ReportBoxError(
                CFG_ADAPTER_UNAVAILABLE,
                f"Database adapter '{profile.adapter}' is not available in this build",
                adapter=profile.adapter,
                available=sorted(SQLALCHEMY_DRIVERS),
            )
        user = quote_plus(str(profile.user or ""))
        password = quote_plus(profile.password() or "")
        database = quote_plus(str(profile.database or ""))
        return f"{driver}://{user}:{password}@{profile.host}:{profile.port}/{database}"

    def connect(self) -> Engine:
        if self.engine is None:
            self.engine = create_engine(self.build_url(), poolclass=NullPool)
        return self.engine

    def execute(self, sql: str, limit: int | None = None) -> list[dict[str, Any]]:
        validate_readonly_sql(sql)
        limit = limit or self.profile.preview_rows
        sql = sql.strip().rstrip(";")
        if not re.search(r"(?is)\b(LIMIT|FETCH)\b", sql):
            sql = f"{sql}\nLIMIT {int(limit)}"

        if mcp.available():
            result = mcp.call_tool("execute_sql", {"sql": sql})
            if isinstance(result, dict):
                rows = result.get("rows")
                if isinstance(rows, list):
                    return rows
            content = result.get("content", []) if isinstance(result, dict) else []
            for item in content:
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
        inspector = inspect(self.connect())
        lines = []
        for schema_name in self.profile.schemas:
            for table in inspector.get_table_names(schema=schema_name):
                columns = [
                    f"{column['name']} ({column['type']})"
                    for column in inspector.get_columns(table, schema=schema_name)
                ]
                lines.append(f"{table}: " + ", ".join(columns))
        return "\n".join(lines)


database = Database()
