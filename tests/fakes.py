"""Test doubles: an in-memory adapter with the Private Banking catalog, and an
in-process database client (the MCP server's service without the transport)."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from src.config import DatabaseProfile
from src.contracts import ForeignKey, SchemaColumn, SchemaTable
from src.db.adapters.base import AdapterResult, Capabilities, Catalog, DatabaseAdapter, PlanInfo

_TABLES = {
    "dim_customer": (["customer_id", "name", "segment", "domicile", "risk_profile"], "customer_id"),
    "dim_account": (["account_id", "account_type", "currency", "opened_date", "status"], "account_id"),
    "dim_product": (["product_id", "product_name", "product_type", "risk_level", "issuer"], "product_id"),
    "dim_date": (["date_id", "full_date", "year", "quarter", "month", "day"], "date_id"),
    "dim_relationship_manager": (["rm_id", "name", "region", "department", "hire_date"], "rm_id"),
    "fact_portfolio": (["portfolio_id", "customer_id", "account_id", "product_id", "date_id", "rm_id",
                        "aum_value", "revenue", "nna_value"], "portfolio_id"),
}
_FKS = [("customer_id", "dim_customer"), ("account_id", "dim_account"), ("product_id", "dim_product"),
        ("date_id", "dim_date"), ("rm_id", "dim_relationship_manager")]


def pb_catalog() -> Catalog:
    tables = [
        SchemaTable(schema_name="public", name=name,
                    columns=[SchemaColumn(name=c, data_type="text") for c in cols], primary_key=[pk])
        for name, (cols, pk) in _TABLES.items()
    ]
    fks = [ForeignKey(schema_name="public", table="fact_portfolio", column=col,
                      ref_schema="public", ref_table=ref, ref_column=col) for col, ref in _FKS]
    return Catalog(adapter="fake", database="postgres", schemas=["public"], tables=tables, foreign_keys=fks)


def fake_profile(**overrides: Any) -> DatabaseProfile:
    values = dict(adapter="fake", database="postgres", schemas=["public"], max_rows=5, preview_rows=5)
    values.update(overrides)
    return DatabaseProfile(**values)


DEFAULT_ROWS = [
    {"segment": "UHNW", "aum": Decimal("12000000.50"), "as_of": dt.date(2024, 12, 31)},
    {"segment": "HNW", "aum": Decimal("5000000.00"), "as_of": dt.date(2024, 12, 31)},
]


class FakeAdapter(DatabaseAdapter):
    name = "fake"
    sqlglot_dialect = "postgres"

    def __init__(self, profile: DatabaseProfile | None = None, rows: list[dict[str, Any]] | None = None) -> None:
        super().__init__(profile or fake_profile())
        self.rows = DEFAULT_ROWS if rows is None else rows
        self.calls: list[dict[str, Any]] = []

    def capabilities(self) -> Capabilities:
        return Capabilities(adapter=self.name, dialect=self.sqlglot_dialect, server_version="fake-1",
                            read_only_method="in-memory", timeout_method="none",
                            supports_explain=True, supports_cancel=False)

    def introspect(self) -> Catalog:
        return pb_catalog()

    def explain(self, sql: str, params: dict[str, Any] | None = None) -> PlanInfo:
        self.calls.append({"op": "explain", "sql": sql, "params": params})
        return PlanInfo(node_type="Seq Scan", total_cost=1.5, plan_rows=2)

    def execute(self, sql: str, params: dict[str, Any] | None, *, max_rows: int, timeout_ms: int) -> AdapterResult:
        self.calls.append({"op": "execute", "sql": sql, "params": params, "max_rows": max_rows, "timeout_ms": timeout_ms})
        columns = list(self.rows[0]) if self.rows else []
        return AdapterResult(columns, self.rows[:max_rows], len(self.rows) > max_rows, 1.0)


class LocalClient:
    """Implements the DatabaseClient protocol in-process, for offline tests."""

    def __init__(self, service) -> None:
        self.service = service

    def capabilities(self):
        return self.service.capabilities()

    def catalog(self):
        return self.service.catalog()

    def explain(self, sql, params=None):
        return self.service.explain(sql, params)

    def execute(self, **kwargs):
        return self.service.execute(**kwargs)


class HashEmbedder:
    """Deterministic bag-of-words embedder for offline index tests (no network)."""

    provider = "hash"
    model = "hash-512"

    def __init__(self) -> None:
        self.calls = 0

    def embed(self, texts):
        import hashlib
        import math

        from src.rag.reranker import words

        self.calls += 1
        vectors = []
        for text in texts:
            vector = [0.0] * 512
            for word in words(text):
                vector[int(hashlib.sha1(word.encode()).hexdigest()[:8], 16) % 512] += 1.0
            norm = math.sqrt(sum(v * v for v in vector)) or 1.0
            vectors.append([v / norm for v in vector])
        return vectors


# One shared fake LLM provider for all tests: set FAKE_LLM["model"] to any object with invoke().
FAKE_LLM: dict = {"model": None}


def _register_fake_llm() -> None:
    from src.llm import register_provider

    register_provider("fake", lambda provider, profile, cfg: FAKE_LLM["model"])


_register_fake_llm()
