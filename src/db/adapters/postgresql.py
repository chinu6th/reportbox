"""PostgreSQL adapter (reference implementation), using psycopg 3.

Read-only enforcement, layered:
1. the login role (reportbox_reader) has only CONNECT, USAGE and SELECT grants;
2. the session starts with default_transaction_read_only=on;
3. every query runs inside an explicit READ ONLY transaction;
4. statement_timeout and lock_timeout are set per transaction.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import sqlglot
from psycopg import errors as pg_errors
from sqlglot import exp

from ...contracts import ForeignKey, SchemaColumn, SchemaTable
from ...observability.errors import DB_CONNECT, DB_PARAMS, DB_QUERY, DB_TIMEOUT, ReportBoxError
from .base import AdapterResult, Capabilities, Catalog, DatabaseAdapter, PlanInfo

_COLUMNS_SQL = """
SELECT c.table_schema, c.table_name, c.column_name, c.data_type, c.is_nullable
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema = ANY(%s) AND t.table_type IN ('BASE TABLE', 'VIEW')
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""

# pg_catalog is used for keys because information_schema hides constraints
# from roles that only hold SELECT.
_KEYS_SQL = """
SELECT n.nspname, cl.relname, con.contype, a.attname, fn.nspname, fcl.relname, fa.attname
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace n ON n.oid = cl.relnamespace
CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
LEFT JOIN pg_class fcl ON fcl.oid = con.confrelid
LEFT JOIN pg_namespace fn ON fn.oid = fcl.relnamespace
LEFT JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = con.confkey[k.ord]
WHERE con.contype IN ('p', 'f') AND n.nspname = ANY(%s)
ORDER BY n.nspname, cl.relname, con.conname, k.ord
"""


def _first_line(error: Exception) -> str:
    return str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__


class PostgresAdapter(DatabaseAdapter):
    name = "postgresql"
    sqlglot_dialect = "postgres"

    def __init__(self, profile) -> None:
        super().__init__(profile)
        self._active: psycopg.Connection | None = None
        self._lock = threading.Lock()
        self._server_version: str | None = None

    # ----------------------------------------------------------------- connection
    def _connect(self) -> psycopg.Connection:
        p = self.profile
        options = (
            f"-c default_transaction_read_only=on "
            f"-c statement_timeout={int(p.statement_timeout_ms)} "
            f"-c lock_timeout={int(p.lock_timeout_ms)} "
            f"-c idle_in_transaction_session_timeout=60000"
        )
        try:
            conn = psycopg.connect(
                host=p.host, port=p.port, dbname=p.database, user=p.user,
                password=p.password(), connect_timeout=10,
                application_name="reportbox", options=options,
            )
        except psycopg.OperationalError as error:
            raise ReportBoxError(
                DB_CONNECT,
                f"Cannot connect to PostgreSQL {p.host}:{p.port}/{p.database} as {p.user}: {_first_line(error)}",
                host=p.host, database=p.database, user=p.user,
            ) from None
        conn.read_only = True
        return conn

    # ----------------------------------------------------------------- parameters
    @staticmethod
    def _bind(sql: str, params: dict[str, Any] | None) -> tuple[str, dict[str, Any] | None]:
        """Convert ``:name`` placeholders to psycopg ``%(name)s`` and check the parameter set."""
        params = params or {}
        tree = sqlglot.parse_one(sql, read="postgres")
        names = sorted({node.name for node in tree.find_all(exp.Placeholder) if node.name})
        missing = sorted(set(names) - set(params))
        unexpected = sorted(set(params) - set(names))
        if missing or unexpected:
            raise ReportBoxError(
                DB_PARAMS, f"Parameters missing {missing}, unexpected {unexpected}",
                missing=missing, unexpected=unexpected,
            )
        if not names:
            return sql, None
        tokens = {name: f"__rbparam_{name}__" for name in names}
        tree = tree.transform(
            lambda node: exp.Var(this=tokens[node.name]) if isinstance(node, exp.Placeholder) and node.name else node
        )
        text = tree.sql(dialect="postgres", comments=False).replace("%", "%%")
        for name, token in tokens.items():
            text = text.replace(token, f"%({name})s")
        return text, {name: params[name] for name in names}

    def _run(self, fn, timeout_ms: int | None = None):
        conn = self._connect()
        with self._lock:
            self._active = conn
        try:
            with conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        if timeout_ms is not None:
                            cur.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
                        return fn(cur)
        except pg_errors.QueryCanceled as error:
            raise ReportBoxError(DB_TIMEOUT, f"Query cancelled: {_first_line(error)}", timeout_ms=timeout_ms) from None
        except psycopg.Error as error:
            raise ReportBoxError(
                DB_QUERY, f"{type(error).__name__}: {_first_line(error)}", sqlstate=getattr(error, "sqlstate", None)
            ) from None
        finally:
            with self._lock:
                self._active = None

    # ----------------------------------------------------------------- interface
    def capabilities(self) -> Capabilities:
        if self._server_version is None:
            self._server_version = self._run(lambda cur: cur.execute("SHOW server_version").fetchone()[0])
        return Capabilities(
            adapter=self.name,
            dialect=self.sqlglot_dialect,
            server_version=self._server_version,
            read_only_method="read-only role + default_transaction_read_only + READ ONLY transaction",
            timeout_method="statement_timeout / lock_timeout per transaction",
            supports_explain=True,
            supports_cancel=True,
        )

    def introspect(self) -> Catalog:
        schemas = list(self.profile.schemas)

        def load(cur):
            columns = cur.execute(_COLUMNS_SQL, (schemas,)).fetchall()
            keys = cur.execute(_KEYS_SQL, (schemas,)).fetchall()
            return columns, keys

        columns, keys = self._run(load)
        tables: dict[tuple[str, str], SchemaTable] = {}
        for schema, table, column, data_type, nullable in columns:
            entry = tables.setdefault((schema, table), SchemaTable(schema_name=schema, name=table, columns=[]))
            entry.columns.append(SchemaColumn(name=column, data_type=data_type, nullable=nullable == "YES"))

        foreign_keys = []
        for schema, table, kind, column, ref_schema, ref_table, ref_column in keys:
            if (schema, table) not in tables:  # not visible to this identity
                continue
            if kind == "p":
                tables[(schema, table)].primary_key.append(column)
            elif (ref_schema, ref_table) in tables:
                foreign_keys.append(ForeignKey(
                    schema_name=schema, table=table, column=column,
                    ref_schema=ref_schema, ref_table=ref_table, ref_column=ref_column,
                ))
        return Catalog(
            adapter=self.name, database=self.profile.database, schemas=schemas,
            tables=list(tables.values()), foreign_keys=foreign_keys,
        )

    def explain(self, sql: str, params: dict[str, Any] | None = None) -> PlanInfo:
        query, args = self._bind(sql, params)

        def plan(cur):
            cur.execute("EXPLAIN (FORMAT JSON) " + query, args)
            return cur.fetchone()[0][0]["Plan"]

        node = self._run(plan, self.profile.statement_timeout_ms)
        return PlanInfo(node_type=node.get("Node Type"), total_cost=node.get("Total Cost"), plan_rows=node.get("Plan Rows"))

    def execute(self, sql: str, params: dict[str, Any] | None, *, max_rows: int, timeout_ms: int) -> AdapterResult:
        query, args = self._bind(sql, params)
        started = time.perf_counter()

        def fetch(cur):
            cur.execute(query, args)
            if cur.description is None:
                return [], []
            return [d.name for d in cur.description], cur.fetchmany(max_rows + 1)

        columns, fetched = self._run(fetch, timeout_ms)
        truncated = len(fetched) > max_rows
        rows = [dict(zip(columns, row)) for row in fetched[:max_rows]]
        return AdapterResult(columns, rows, truncated, (time.perf_counter() - started) * 1000)

    def cancel(self) -> None:
        with self._lock:
            conn = self._active
        if conn is not None:
            conn.cancel_safe()
