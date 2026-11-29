"""Draft a data dictionary for an application from its live database.

Combines: the live catalog (tables, columns, types, keys) seen by the app's
read-only login + business meanings from an existing spreadsheet (optional) +
sample values / ranges read from the data. PII columns (policy.yaml) get no samples.
The output is a DRAFT for the data owner to review before it becomes a knowledge source.

Usage:
    python -m src.tools.draft_dictionary --meanings "docs/Data Dictionary.xlsx" \
        --out knowledge/private_banking/data_dictionary.yaml
"""
from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import yaml

from ..config import get_config
from ..db.adapters import create_adapter
from ..db.service import json_value
from ..safety import load_policy

CATEGORY_LIMIT = 15
NUMERIC = ("numeric", "integer", "bigint", "smallint", "real", "double", "decimal")


def _meanings(path: Path | None) -> dict[tuple[str, str], str]:
    if not path:
        return {}
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    rows = list(sheet.iter_rows(values_only=True))
    header = [str(h).strip().lower() if h else "" for h in rows[0]]
    t, c, m = header.index("table_name"), header.index("column_name"), header.index("business_meaning")
    return {(str(r[t]).lower(), str(r[c]).lower()): str(r[m]) for r in rows[1:] if r[t] and r[c] and r[m]}


def _profile_column(adapter, schema: str, table: str, column: str, data_type: str) -> dict[str, Any]:
    ref = f'"{schema}"."{table}"'
    col = f'"{column}"'
    run = lambda sql: adapter.execute(sql, None, max_rows=CATEGORY_LIMIT + 1, timeout_ms=15000).rows  # noqa: E731
    distinct = run(f"SELECT count(DISTINCT {col}) AS n FROM {ref}")[0]["n"]
    if data_type.startswith(NUMERIC) or data_type in ("date", "timestamp without time zone", "timestamp with time zone"):
        row = run(f"SELECT min({col}) AS lo, max({col}) AS hi FROM {ref}")[0]
        return {"distinct": distinct, "range": [json_value(row["lo"]), json_value(row["hi"])]}
    if distinct <= CATEGORY_LIMIT:
        values = [json_value(r["v"]) for r in run(f"SELECT DISTINCT {col} AS v FROM {ref} WHERE {col} IS NOT NULL ORDER BY 1")]
        return {"distinct": distinct, "categories": values}
    examples = [json_value(r["v"]) for r in run(f"SELECT {col} AS v FROM {ref} WHERE {col} IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 5")]
    return {"distinct": distinct, "examples": examples}


def build_draft(meanings_path: Path | None) -> dict[str, Any]:
    config = get_config()
    profile = config.database()
    adapter = create_adapter(profile)
    policy = load_policy(config)
    catalog = adapter.introspect()
    meanings = _meanings(meanings_path)
    fks = {(f.schema_name, f.table, f.column): f"{f.ref_schema}.{f.ref_table}.{f.ref_column}" for f in catalog.foreign_keys}

    tables = []
    for table in catalog.tables:
        columns = []
        for column in table.columns:
            qualified = f"{table.schema_name}.{table.name}.{column.name}"
            entry: dict[str, Any] = {
                "name": column.name,
                "type": column.data_type,
                "meaning": meanings.get((table.name.lower(), column.name.lower()), "TODO: describe"),
            }
            if column.name in table.primary_key:
                entry["key"] = "primary key"
            if (table.schema_name, table.name, column.name) in fks:
                entry["key"] = f"foreign key -> {fks[(table.schema_name, table.name, column.name)]}"
            if policy.is_pii(qualified):
                entry["pii"] = True
                entry["samples"] = "withheld (PII)"
            elif "key" not in entry:
                entry.update(_profile_column(adapter, table.schema_name, table.name, column.name, column.data_type))
            columns.append(entry)
        tables.append({"name": f"{table.schema_name}.{table.name}", "description": "TODO: describe",
                       "grain": "TODO: one row per ...", "columns": columns})
    return {
        "app_id": config.app.app_id,
        "version": 1,
        "status": "draft",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "generated_from": {
            "database_profile": config.app.database_profile,
            "adapter": profile.adapter,
            "catalog_hash": catalog.catalog_hash,
            "meanings": str(meanings_path) if meanings_path else None,
            "policy_version": policy.version,
        },
        "tables": tables,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draft a data dictionary from the live database.")
    parser.add_argument("--meanings", type=Path, help="spreadsheet with table_name, column_name, business_meaning")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    draft = build_draft(args.meanings)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(yaml.safe_dump(draft, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    print(f"Wrote {args.out} ({len(draft['tables'])} tables). Review it, fill the TODOs, set status: reviewed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
