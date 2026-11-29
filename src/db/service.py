"""Read-query service: the guarded execution boundary.

The MCP server exposes this service. It never trusts the caller:
1. an approval reference must be present                         (RB-APPROVAL-001)
2. the SQL text must match the approved hash                     (RB-APPROVAL-002)
3. the SQL is validated again, here, against the live catalog     (RB-SQL-*)
4. :name parameters must match exactly                           (RB-DB-005)
5. the adapter runs it read-only with row cap and timeout          (RB-DB-*)
Every outcome is logged; executions and failures are also audited (no result rows).
"""
from __future__ import annotations

import base64
import datetime as dt
import decimal
import time
import uuid
from typing import Any

from ..config import get_config
from ..config.schemas import DatabaseProfile
from ..contracts import QueryResult, sha256_text
from ..observability import Event, ReportBoxError, log_event, request_context
from ..observability.errors import APPROVAL_HASH, APPROVAL_MISSING, DB_PARAMS
from ..safety import Policy, ValidatedSQL, load_policy, validate_sql
from .adapters import Catalog, DatabaseAdapter, create_adapter


def json_value(value: Any) -> Any:
    """Make database values JSON-native for transport and reporting."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


class ReadQueryService:
    def __init__(self, adapter: DatabaseAdapter, profile: DatabaseProfile, policy: Policy, *, audit: bool = True) -> None:
        self.adapter = adapter
        self.profile = profile
        self.policy = policy
        self.audit_enabled = audit
        self._catalog: Catalog | None = None

    @classmethod
    def from_config(cls, config: Any = None) -> "ReadQueryService":
        config = config or get_config()
        profile = config.database()
        return cls(create_adapter(profile), profile, load_policy(config))

    # ----------------------------------------------------------------- helpers
    def _audit(self, event: Event, **fields: Any) -> None:
        if self.audit_enabled:
            from ..audit import audit_event

            audit_event(event, actor="mcp_server", **fields)

    def catalog(self) -> Catalog:
        """Introspected once per process; restart to pick up schema changes."""
        if self._catalog is None:
            self._catalog = self.adapter.introspect()
        return self._catalog

    def capabilities(self) -> dict[str, Any]:
        caps = self.adapter.capabilities().model_dump()
        catalog = self.catalog()
        caps.update(
            schemas=list(self.profile.schemas),
            max_rows=self.profile.max_rows,
            preview_rows=self.profile.preview_rows,
            statement_timeout_ms=self.profile.statement_timeout_ms,
            policy_version=self.policy.version,
            catalog_hash=catalog.catalog_hash,
            table_count=len(catalog.tables),
        )
        return caps

    def validate(self, sql: str) -> ValidatedSQL:
        validated = validate_sql(
            sql, self.catalog(), dialect=self.adapter.sqlglot_dialect,
            max_rows=self.profile.max_rows, policy=self.policy,
        )
        result = validated.result
        if validated.passed:
            log_event(Event.SQL_VALIDATED, "SQL passed validation", sql_hash=result.sql_hash[:12],
                      tables=result.tables, pii_columns=result.pii_columns)
        else:
            log_event(Event.SQL_REJECTED, "; ".join(result.messages), outcome="warn",
                      error_code=validated.first_code, sql_hash=result.sql_hash[:12],
                      reason_codes=result.reason_codes)
        return validated

    def _require_valid(self, sql: str) -> ValidatedSQL:
        validated = self.validate(sql)
        if not validated.passed:
            raise ReportBoxError(
                validated.first_code or "RB-SQL-001", "; ".join(validated.result.messages),
                reason_codes=validated.result.reason_codes,
            )
        return validated

    @staticmethod
    def _check_params(validated: ValidatedSQL, params: dict[str, Any] | None) -> dict[str, Any]:
        params = params or {}
        expected = set(validated.result.parameters)
        missing, unexpected = sorted(expected - set(params)), sorted(set(params) - expected)
        if missing or unexpected:
            raise ReportBoxError(DB_PARAMS, f"Parameters missing {missing}, unexpected {unexpected}",
                                 missing=missing, unexpected=unexpected)
        return params

    # ----------------------------------------------------------------- operations
    def explain(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        validated = self._require_valid(sql)
        params = self._check_params(validated, params)
        started = time.perf_counter()
        plan = self.adapter.explain(validated.executable_sql or sql, params)
        log_event(Event.DB_EXPLAINED, "query planned", duration_ms=(time.perf_counter() - started) * 1000,
                  total_cost=plan.total_cost, plan_rows=plan.plan_rows)
        return {"validation": validated.result.model_dump(), "plan": plan.model_dump()}

    def execute(
        self,
        *,
        request_id: str,
        sql: str,
        sql_hash: str,
        approval_ref: str,
        params: dict[str, Any] | None = None,
        max_rows: int | None = None,
    ) -> QueryResult:
        with request_context(request_id):
            try:
                return self._execute(sql, sql_hash, approval_ref, params, max_rows)
            except ReportBoxError as error:
                log_event(Event.DB_FAILED, error.message, outcome="fail", error_code=error.code,
                          sql_hash=(sql_hash or "")[:12])
                self._audit(Event.DB_FAILED, outcome="fail", error_code=error.code, message=error.message,
                            sql_hash=sql_hash, approval_ref=approval_ref, adapter=self.adapter.name)
                raise

    def _execute(self, sql: str, sql_hash: str, approval_ref: str, params: dict[str, Any] | None,
                 max_rows: int | None) -> QueryResult:
        if not approval_ref or not approval_ref.strip():
            raise ReportBoxError(APPROVAL_MISSING, "No approval reference supplied; execution refused")
        actual = sha256_text(sql or "")
        if actual != sql_hash:
            raise ReportBoxError(APPROVAL_HASH, "SQL text does not match the approved hash",
                                 approved_hash=(sql_hash or "")[:12], actual_hash=actual[:12])
        validated = self._require_valid(sql)
        params = self._check_params(validated, params)
        limit = min(max_rows or self.profile.max_rows, self.profile.max_rows)

        outcome = self.adapter.execute(
            validated.executable_sql or sql, params, max_rows=limit, timeout_ms=self.profile.statement_timeout_ms
        )
        result = QueryResult(
            execution_id=f"EX-{uuid.uuid4().hex[:12]}",
            adapter=self.adapter.name,
            columns=outcome.columns,
            rows=[{key: json_value(value) for key, value in row.items()} for row in outcome.rows],
            row_count=len(outcome.rows),
            truncated=outcome.truncated,
            duration_ms=round(outcome.duration_ms, 1),
            sql_hash=actual,
        )
        log_event(Event.DB_EXECUTED, f"{result.row_count} rows", duration_ms=outcome.duration_ms,
                  execution_id=result.execution_id, adapter=result.adapter, sql_hash=actual[:12],
                  row_count=result.row_count, truncated=result.truncated, approval_ref=approval_ref)
        self._audit(Event.DB_EXECUTED, execution_id=result.execution_id, adapter=result.adapter,
                    sql_hash=actual, approval_ref=approval_ref, row_count=result.row_count,
                    truncated=result.truncated, tables=validated.result.tables,
                    policy_version=self.policy.version, catalog_hash=validated.result.catalog_hash)
        return result
