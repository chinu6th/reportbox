"""Deterministic SQL validation (planner §10). No LLM is involved.

Checks, in order:
1. exactly one statement that parses in the database's dialect      RB-SQL-001 / 002
2. the statement is a query (SELECT / WITH ... SELECT / set operation) RB-SQL-003
3. no write, DDL, INTO, locking or session construct anywhere        RB-SQL-004
4. no forbidden function                                              RB-SQL-005
5. every table exists in the catalog of an allowlisted schema         RB-SQL-006
6. every column resolves unambiguously                                RB-SQL-007
7. no column blocked by the data policy                               RB-SQL-008
Then a row cap is applied by rewriting the AST (never by string concatenation),
tables are schema-qualified and comments are removed. The result is bound to the
exact SQL text by its SHA-256 hash.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from ..contracts import ValidationResult, sha256_text
from ..db.adapters.base import Catalog
from ..observability.errors import (
    SQL_COLUMN,
    SQL_FORBIDDEN,
    SQL_FUNCTION,
    SQL_MULTIPLE,
    SQL_NOT_SELECT,
    SQL_PARSE,
    SQL_POLICY,
    SQL_TABLE,
)
from .policy import Policy

_FORBIDDEN_NAMES = [
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "TruncateTable",
    "Command", "Into", "Lock", "Set", "Transaction", "Commit", "Rollback", "Grant", "Revoke", "Copy",
    "Use", "Pragma", "LoadData", "Analyze", "Cache", "Uncache", "Refresh", "Kill", "Describe",
]
FORBIDDEN_NODES = tuple(getattr(exp, name) for name in _FORBIDDEN_NAMES if hasattr(exp, name))
QUERY_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

DENIED_FUNCTIONS: dict[str, set[str]] = {
    "postgres": {
        "pg_sleep", "pg_sleep_for", "pg_sleep_until",
        "dblink", "dblink_exec", "dblink_connect", "dblink_send_query",
        "lo_import", "lo_export", "lo_get", "lo_put", "lo_from_bytea", "lo_unlink",
        "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "pg_file_write",
        "set_config", "current_setting", "pg_reload_conf", "pg_rotate_logfile",
        "pg_terminate_backend", "pg_cancel_backend", "pg_switch_wal", "pg_create_restore_point",
        "pg_advisory_lock", "pg_advisory_xact_lock", "pg_try_advisory_lock", "pg_try_advisory_xact_lock",
        "pg_logical_emit_message", "nextval", "setval",
        "query_to_xml", "query_to_xml_and_xmlschema", "table_to_xml", "cursor_to_xml",
    },
}


@dataclass
class ValidatedSQL:
    result: ValidationResult
    executable_sql: str | None = None
    messages: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.result.passed

    @property
    def first_code(self) -> str | None:
        return self.result.reason_codes[0] if self.result.reason_codes else None


def _function_name(node: exp.Func) -> str:
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()


def validate_sql(sql: str, catalog: Catalog, *, dialect: str, max_rows: int, policy: Policy) -> ValidatedSQL:
    codes: list[str] = []
    messages: list[str] = []
    tables_used: list[str] = []
    columns_used: list[str] = []
    pii: list[str] = []
    parameters: list[str] = []

    def fail(code: str, message: str) -> None:
        if code not in codes:
            codes.append(code)
        messages.append(f"{code}: {message}")

    def finish(executable: str | None = None) -> ValidatedSQL:
        result = ValidationResult(
            passed=not codes,
            reason_codes=codes,
            messages=messages,
            tables=sorted(set(tables_used)),
            columns=sorted(set(columns_used)),
            pii_columns=sorted(set(pii)),
            parameters=parameters,
            sql_hash=sha256_text(sql or ""),
            dialect=dialect,
            policy_version=policy.version,
            catalog_hash=catalog.catalog_hash,
        )
        return ValidatedSQL(result, executable if not codes else None, messages)

    # 1. parse ---------------------------------------------------------------
    if not isinstance(sql, str) or not sql.strip():
        fail(SQL_PARSE, "SQL is empty")
        return finish()
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except ParseError as error:
        fail(SQL_PARSE, f"cannot parse SQL: {str(error).splitlines()[0]}")
        return finish()
    if not statements:
        fail(SQL_PARSE, "SQL is empty")
        return finish()
    if len(statements) > 1:
        fail(SQL_MULTIPLE, f"{len(statements)} statements found; exactly one is allowed")
        return finish()

    root = statements[0]
    while isinstance(root, (exp.Paren, exp.Subquery)) and isinstance(root.this, exp.Expression):
        root = root.this

    # 2. statement type --------------------------------------------------------
    if not isinstance(root, QUERY_ROOTS):
        fail(SQL_NOT_SELECT, f"{type(root).__name__} statements are not allowed; only SELECT queries")
        return finish()

    # 3. forbidden constructs anywhere in the tree -------------------------------
    for node in root.find_all(*FORBIDDEN_NODES):
        label = "SELECT INTO" if isinstance(node, exp.Into) else "FOR UPDATE/SHARE" if isinstance(node, exp.Lock) else type(node).__name__.upper()
        fail(SQL_FORBIDDEN, f"{label} is not allowed")
    for node in root.find_all(exp.Placeholder):
        if node.name:
            parameters.append(node.name)
        else:
            fail(SQL_FORBIDDEN, "positional parameters are not allowed; use :name")
    if root.find(exp.Parameter):
        fail(SQL_FORBIDDEN, "positional parameters ($1) are not allowed; use :name")
    parameters = sorted(set(parameters))
    if codes:
        return finish()

    # 4. functions ---------------------------------------------------------------
    denied = DENIED_FUNCTIONS.get(dialect, set()) | {f.lower() for f in policy.denied_functions}
    for node in root.find_all(exp.Func):
        name = _function_name(node)
        if name in denied:
            fail(SQL_FUNCTION, f"function {name}() is not allowed")

    # 5. tables ------------------------------------------------------------------
    working = root.copy()
    cte_names = {cte.alias_or_name.lower() for cte in working.find_all(exp.CTE)}
    allowed_schemas = [s.lower() for s in catalog.schemas]
    for table in working.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # table-valued function; checked as a function above
        name = table.name.lower()
        schema = (table.db or "").lower()
        if table.catalog and table.catalog.lower() != (catalog.database or "").lower():
            fail(SQL_TABLE, f"cross-database reference {table.catalog}.{schema}.{name} is not allowed")
            continue
        if not schema and name in cte_names:
            continue
        if schema:
            if schema not in allowed_schemas:
                fail(SQL_TABLE, f"schema '{schema}' is not allowed (allowed: {allowed_schemas})")
                continue
            if catalog.table(schema, name) is None:
                fail(SQL_TABLE, f"table {schema}.{name} does not exist or is not visible")
                continue
            tables_used.append(f"{schema}.{name}")
        else:
            matches = [t for t in catalog.find(name) if t.schema_name.lower() in allowed_schemas]
            if not matches:
                fail(SQL_TABLE, f"table {name} does not exist in the allowed schemas")
                continue
            if len(matches) > 1:
                fail(SQL_TABLE, f"table {name} is ambiguous; qualify it with a schema")
                continue
            table.set("db", exp.to_identifier(matches[0].schema_name))
            tables_used.append(f"{matches[0].schema_name}.{name}")
    if codes:
        return finish()

    # 6. columns -----------------------------------------------------------------
    try:
        qualified = qualify(
            working.copy(),
            dialect=dialect,
            schema=MappingSchema(catalog.sqlglot_mapping(), dialect=dialect),
            validate_qualify_columns=True,
            quote_identifiers=False,
        )
        for scope in traverse_scope(qualified):
            for column in scope.columns:
                source = scope.sources.get(column.table)
                if isinstance(source, exp.Table):
                    columns_used.append(f"{source.db}.{source.name}.{column.name}")
    except OptimizeError as error:
        fail(SQL_COLUMN, str(error).splitlines()[0])
        return finish()

    # 7. policy ------------------------------------------------------------------
    for column in sorted(set(columns_used)):
        if policy.is_denied(column):
            fail(SQL_POLICY, f"column {column} is blocked by policy {policy.version}")
        elif policy.is_pii(column):
            pii.append(column)
    if codes:
        return finish()

    # Row cap (max_rows + 1 lets the executor detect truncation) -------------------
    limit = working.args.get("limit")
    existing = None
    if isinstance(limit, exp.Limit) and isinstance(limit.expression, exp.Literal) and limit.expression.is_int:
        existing = int(limit.expression.this)
    if existing is None or existing > max_rows:
        working = working.limit(max_rows + 1)

    # Keep :name placeholders in the executable text; the adapter binds them.
    working = working.transform(
        lambda node: exp.Var(this=f":{node.name}") if isinstance(node, exp.Placeholder) and node.name else node
    )
    return finish(working.sql(dialect=dialect, comments=False))
