"""Freeze a delivered, approved report into an immutable, parameterized definition (no LLM).

    1. eligibility: the delivery manifest has a passed verification, a SQL approval on its SQL hash
       and a report approval on its report hash
    2. parameterize: each parameter's default must appear exactly once as a literal in the approved
       SQL; that literal becomes ``:name`` (dates become ``CAST(:name AS DATE)``)
    3. validate the parameterized SQL (same validator and policy as authoring)
    4. equivalence: run it with the defaults; the (masked) rows must equal the approved rows, and the
       report approval hash must recompute from them. Otherwise nothing is frozen.
    5. write reports/<app>/<report_id>/<version>/definition.yaml once, record its SHA-256 in the catalog
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from ..contracts import Approval, ParameterSpec, ReportDefinition, ReportSpec, SortSpec, report_hash, sha256_text
from ..observability import Event, ReportBoxError, log_event, request_context
from ..observability.errors import FREEZE_NOT_ELIGIBLE, FREEZE_NOT_EQUIVALENT, FREEZE_PARAMETER
from .catalog import next_version, write_definition
from .dataset import mask_rows, pick_label_column, profile
from .exports import MANIFEST, rows_fingerprint
from .narrative import default_template, template_title

TYPES = ("string", "integer", "number", "date", "boolean")


def load_manifest(exports_dir: Path, app_id: str, request_id: str) -> dict:
    path = exports_dir / app_id / request_id / MANIFEST
    if not path.exists():
        raise ReportBoxError(FREEZE_NOT_ELIGIBLE, f"No delivered report for request {request_id} ({path} missing)")
    return json.loads(path.read_text(encoding="utf-8"))


def parse_parameter(text: str) -> ParameterSpec:
    """'as_of=date:2024-12-31' or 'min_value=number:10000000' (value = default = the approved literal)."""
    try:
        name, rest = text.split("=", 1)
        kind, default = rest.split(":", 1)
    except ValueError:
        raise ReportBoxError(FREEZE_PARAMETER, f"Parameter '{text}' must look like name=type:default") from None
    kind = kind.strip().lower()
    if kind not in TYPES:
        raise ReportBoxError(FREEZE_PARAMETER, f"Parameter type '{kind}' must be one of {TYPES}")
    value: Any = default.strip()
    try:
        if kind == "integer":
            value = int(value)
        elif kind == "number":
            value = float(value)
        elif kind == "date":
            value = dt.date.fromisoformat(value).isoformat()
        elif kind == "boolean":
            value = value.lower() in ("1", "true", "yes")
    except ValueError:
        raise ReportBoxError(FREEZE_PARAMETER, f"Default '{default}' is not a valid {kind}") from None
    return ParameterSpec(name=name.strip(), type=kind, required=True, default=value)


def _matches(literal: exp.Literal, spec: ParameterSpec) -> bool:
    if spec.type in ("integer", "number"):
        if literal.is_string:
            return False
        try:
            return float(literal.this) == float(spec.default)
        except ValueError:
            return False
    return literal.is_string and literal.this == str(spec.default)


def parameterize(sql: str, dialect: str, parameters: list[ParameterSpec]) -> str:
    tree = sqlglot.parse_one(sql, read=dialect)
    for spec in parameters:
        found = [lit for lit in tree.find_all(exp.Literal) if _matches(lit, spec)]
        if len(found) != 1:
            raise ReportBoxError(FREEZE_PARAMETER, f"Value {spec.default!r} for '{spec.name}' appears {len(found)} "
                                                   "time(s) in the approved SQL; it must appear exactly once")
        literal = found[0]
        if literal.find_ancestor(exp.Limit, exp.Offset):
            raise ReportBoxError(FREEZE_PARAMETER, f"'{spec.name}' is a LIMIT/OFFSET value; row limits stay fixed")
        placeholder = exp.Var(this=f":{spec.name}")
        is_cast = isinstance(literal.parent, exp.Cast)
        literal.replace(placeholder if spec.type != "date" or is_cast
                        else exp.Cast(this=placeholder, to=exp.DataType.build("date")))
    return tree.sql(dialect=dialect, pretty=True)


def _last(approvals: list[Approval], kind: str) -> Approval | None:
    granted = [a for a in approvals if a.kind == kind and a.decision == "approve"]
    return granted[-1] if granted else None


def freeze_report(manifest: dict, *, report_id: str, parameters: list[ParameterSpec], gateway: Any,
                  reports_dir: Path, actor: str, description: str = "", narrative_template: str | None = None,
                  activate: bool = True, masking: str = "pseudonym", title: str | None = None
                  ) -> tuple[ReportDefinition, Path]:
    """Logged under the source request id, so the freeze appears in that request's case log."""
    with request_context(manifest["request_id"], manifest.get("app_id")):
        return _freeze(manifest, report_id=report_id, parameters=parameters, gateway=gateway,
                       reports_dir=reports_dir, actor=actor, description=description,
                       narrative_template=narrative_template, activate=activate, masking=masking, title=title)


def _freeze(manifest: dict, *, report_id: str, parameters: list[ParameterSpec], gateway: Any, reports_dir: Path,
            actor: str, description: str, narrative_template: str | None, activate: bool, masking: str,
            title: str | None) -> tuple[ReportDefinition, Path]:
    approvals = [Approval.model_validate(a) for a in manifest.get("approvals", [])]
    sql_ok, report_ok = _last(approvals, "sql"), _last(approvals, "report")
    if not manifest.get("verification_passed"):
        raise ReportBoxError(FREEZE_NOT_ELIGIBLE, "The delivered report did not pass verification")
    if sql_ok is None or sql_ok.artifact_hash != manifest["sql_hash"] or sha256_text(manifest["sql"]) != manifest["sql_hash"]:
        raise ReportBoxError(FREEZE_NOT_ELIGIBLE, "The SQL in the delivery is not the approved SQL")
    if report_ok is None or report_ok.artifact_hash != manifest["report_hash"]:
        raise ReportBoxError(FREEZE_NOT_ELIGIBLE, "The delivered report has no matching report approval")
    if manifest.get("dialect") and manifest["dialect"] != gateway.dialect:
        raise ReportBoxError(FREEZE_NOT_ELIGIBLE, f"Delivered on {manifest['dialect']}, freezing on {gateway.dialect}")
    names = [p.name for p in parameters]
    if len(set(names)) != len(names):
        raise ReportBoxError(FREEZE_PARAMETER, f"Duplicate parameter names in {names}")

    sql = parameterize(manifest["sql"], gateway.dialect, parameters)
    validated = gateway.validate(sql)
    if not validated.passed:
        raise ReportBoxError(FREEZE_PARAMETER, "Parameterized SQL failed validation: " + "; ".join(validated.result.messages))
    if sorted(validated.result.parameters) != sorted(names):
        raise ReportBoxError(FREEZE_PARAMETER, f"SQL parameters {validated.result.parameters} differ from {names}")

    defaults = {p.name: p.default for p in parameters}
    result = gateway.execute(sql=sql, sql_hash=sha256_text(sql), params=defaults or None,
                             approval_ref=f"FREEZE:{manifest['request_id']}", max_rows=gateway.profile.max_rows)
    masked = list(manifest.get("masked_columns", []))
    rows = mask_rows(result.rows, masked, masking)
    if result.columns != manifest["columns"] or rows_fingerprint(rows) != manifest["rows_hash"]:
        raise ReportBoxError(FREEZE_NOT_EQUIVALENT,
                             f"With its defaults the parameterized SQL returns {result.row_count} row(s) that differ "
                             f"from the {manifest['row_count']} approved row(s)")
    if report_hash(manifest["spec"], manifest["sql_hash"], rows) != report_ok.artifact_hash:
        raise ReportBoxError(FREEZE_NOT_EQUIVALENT, "The report approval does not cover this data")

    spec = ReportSpec.model_validate(manifest["spec"])
    label = spec.chart.x or pick_label_column(rows, result.columns)
    data = profile(rows, result.columns, label_column=label)
    meta = manifest.get("run_meta", {})
    definition = ReportDefinition(
        app_id=manifest["app_id"], report_id=report_id, version=next_version(reports_dir, report_id),
        title=title or template_title(spec.title, parameters), description=description or manifest.get("request_text", ""),
        adapter=gateway.adapter_name, dialect=gateway.dialect, sql=sql, sql_hash=sha256_text(sql),
        parameters=parameters, columns=result.columns, masked_columns=masked, chart=spec.chart,
        table_columns=spec.table_columns, extra_charts=spec.extra_charts,
        narrative_template=narrative_template or default_template(spec.chart, data.numeric_columns(), label),
        limit=manifest.get("limit"), sort=[SortSpec.model_validate(s) for s in manifest.get("sort", [])],
        approvals=approvals, prompt_versions=meta.get("prompt_versions", {}),
        model_versions=meta.get("llm_profiles", {}), index_version=meta.get("index_version"),
        catalog_hash=validated.result.catalog_hash, policy_version=validated.result.policy_version,
        source_request_id=manifest["request_id"], approved_sql_hash=manifest["sql_hash"],
        report_hash=manifest["report_hash"], data_fingerprint=manifest["rows_hash"], frozen_by=actor,
    )
    path = write_definition(reports_dir, definition, activate=activate)
    from ..audit import audit_event

    audit_event(Event.REPORT_FROZEN, actor=actor, report_id=report_id, version=definition.version,
                source_request_id=manifest["request_id"], sql_hash=definition.sql_hash,
                approved_sql_hash=definition.approved_sql_hash, parameters=names, activated=activate)
    log_event(Event.REPORT_FROZEN, f"{report_id} v{definition.version} frozen", path=str(path), parameters=names)
    return definition, path


def freezable_literals(sql: str, dialect: str) -> list[dict]:
    """Literals that could become parameters: [{value, type, count}] (LIMIT/OFFSET values excluded).
    Only literals that appear once can be chosen; the others are listed so the reviewer sees why."""
    import re as _re

    found: dict[tuple[str, str], int] = {}
    for literal in sqlglot.parse_one(sql, read=dialect).find_all(exp.Literal):
        if literal.find_ancestor(exp.Limit, exp.Offset):
            continue
        if literal.is_string:
            kind = "date" if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", literal.this) else "string"
        else:
            kind = "integer" if _re.fullmatch(r"-?\d+", literal.this) else "number"
        found[(literal.this, kind)] = found.get((literal.this, kind), 0) + 1
    return [{"value": value, "type": kind, "count": count} for (value, kind), count in found.items()]
