"""PROD runtime: run frozen catalog reports. No LLM, RAG, agent or workflow code is imported
(enforced by tests/unit/test_architecture.py and a subprocess test with those packages blocked).

    load (catalog pointer + SHA-256 check) -> check app / adapter / dialect -> validate parameters
    -> execute the frozen SQL via MCP (server re-validates and checks the hash) -> mask PII
    -> deterministic chart + narrative -> invariants (Agent D's checks) -> PDF/CSV/XLSX -> audit

    python -m src.runtime.prod_runner list
    python -m src.runtime.prod_runner run top_items_report --param as_of=2024-06-30 --param min_value=5000000
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..audit import audit_event
from ..config import get_config
from ..contracts import (
    ParameterSpec,
    ReportDefinition,
    ReportSpec,
    Requirement,
    VerificationCheck,
    VerificationResult,
)
from ..observability import Event, ReportBoxError, log_event, new_request_id, request_context, setup_logging
from ..observability.errors import PROD_ENVIRONMENT, PROD_PARAMETER, VERIFY_FAILED
from ..reporting.catalog import app_reports_dir, definition_path, file_sha256, list_reports, load_definition
from ..reporting.charts import render_charts
from ..reporting.dataset import mask_rows, pick_label_column
from ..reporting.exports import ReportPackage, write_outputs
from ..reporting.narrative import params_text, render, render_title
from ..reporting.verify import verify_report


@dataclass
class ProdRun:
    request_id: str
    definition: ReportDefinition
    parameters: dict
    columns: list[str]
    rows: list[dict]
    narrative: str
    verification: VerificationResult
    files: list[dict] = field(default_factory=list)
    chart_path: str = ""                                       # main chart
    chart_paths: list[str] = field(default_factory=list)      # every chart drawn, main first


def coerce_parameters(definition: ReportDefinition, raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and convert user input against the frozen parameter specs (JSON-native result)."""
    raw = dict(raw or {})
    known = {p.name: p for p in definition.parameters}
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise ReportBoxError(PROD_PARAMETER, f"Unknown parameter(s) {unknown}; this report takes {sorted(known)}")
    values: dict[str, Any] = {}
    for name, spec in known.items():
        value = raw.get(name)
        if value is None or value == "":
            if spec.default is None and spec.required:
                raise ReportBoxError(PROD_PARAMETER, f"Parameter '{name}' is required")
            value = spec.default
        values[name] = _coerce(spec, value)
    return values


def _coerce(spec: ParameterSpec, value: Any) -> Any:
    try:
        if spec.type == "date":
            result: Any = value.isoformat() if isinstance(value, dt.date) else dt.date.fromisoformat(str(value)).isoformat()
        elif spec.type == "integer":
            number = float(value)
            if not number.is_integer():
                raise ValueError
            result = int(number)
        elif spec.type == "number":
            result = float(value)
        elif spec.type == "boolean":
            text = str(value).strip().lower()
            if text not in ("true", "false", "1", "0", "yes", "no"):
                raise ValueError
            result = text in ("true", "1", "yes")
        else:
            result = str(value)
    except (TypeError, ValueError):
        raise ReportBoxError(PROD_PARAMETER, f"Parameter '{spec.name}' must be a {spec.type}, got {value!r}") from None
    if spec.allowed_values is not None and result not in spec.allowed_values:
        raise ReportBoxError(PROD_PARAMETER, f"Parameter '{spec.name}' must be one of {spec.allowed_values}")
    if isinstance(result, (int, float)) and not isinstance(result, bool):
        if spec.minimum is not None and result < spec.minimum or spec.maximum is not None and result > spec.maximum:
            raise ReportBoxError(PROD_PARAMETER, f"Parameter '{spec.name}' must be within "
                                                 f"[{spec.minimum}, {spec.maximum}], got {result}")
    return result


class ProdRunner:
    def __init__(self, *, gateway: Any = None, config: Any = None) -> None:
        self.config = config or get_config()
        self._gateway = gateway

    @property
    def gateway(self) -> Any:
        if self._gateway is None:
            from ..db import get_gateway

            self._gateway = get_gateway()
        return self._gateway

    @property
    def reports_dir(self) -> Path:
        return app_reports_dir(self.config)

    def catalog(self) -> list[dict]:
        return list_reports(self.reports_dir)

    def load(self, report_id: str, version: str | None = None) -> ReportDefinition:
        return load_definition(self.reports_dir, report_id, version)

    def _check_environment(self, definition: ReportDefinition) -> None:
        gateway, app_id = self.gateway, self.config.app.app_id
        problems = []
        if definition.app_id != app_id:
            problems.append(f"application {definition.app_id} != {app_id}")
        if definition.adapter != gateway.adapter_name:
            problems.append(f"adapter {definition.adapter} != {gateway.adapter_name}")
        if definition.dialect != gateway.dialect:
            problems.append(f"dialect {definition.dialect} != {gateway.dialect}")
        if problems:
            raise ReportBoxError(PROD_ENVIRONMENT, "Frozen for another environment: " + "; ".join(problems))

    def run(self, report_id: str, params: dict[str, Any] | None = None, *, version: str | None = None,
            actor: str = "prod-user", formats: list[str] | None = None, request_id: str | None = None) -> ProdRun:
        request_id = request_id or new_request_id()
        with request_context(request_id, self.config.app.app_id):
            log_event(Event.PROD_RUN_STARTED, f"{report_id} {version or '(active)'}", report_id=report_id,
                      environment=self.config.settings.environment)
            try:
                run = self._run(request_id, report_id, params, version, actor, formats)
            except ReportBoxError as error:
                log_event(Event.PROD_RUN_FAILED, error.message, outcome="fail", error_code=error.code)
                audit_event(Event.PROD_RUN_FAILED, actor=actor, report_id=report_id, version=version,
                            error_code=error.code, message=error.message, parameters=params)
                raise
        return run

    def _run(self, request_id: str, report_id: str, raw_params: dict | None, version: str | None,
             actor: str, formats: list[str] | None) -> ProdRun:
        definition = self.load(report_id, version)
        self._check_environment(definition)
        params = coerce_parameters(definition, raw_params)
        gateway = self.gateway
        validated = gateway.validate(definition.sql)  # the MCP server validates again before executing
        if validated.passed and definition.catalog_hash and validated.result.catalog_hash != definition.catalog_hash:
            log_event(Event.PROD_RUN_STARTED, "database catalog changed since the report was frozen", outcome="warn")
        result = gateway.execute(sql=definition.sql, sql_hash=definition.sql_hash, params=params or None,
                                 approval_ref=f"FROZEN:{definition.report_id}@{definition.version}",
                                 max_rows=gateway.profile.max_rows)
        policy = gateway.policy
        masked = [c for c in dict.fromkeys(definition.masked_columns + validated.result.pii_output_columns)
                  if c in result.columns] if policy.pii_masking != "none" else []
        rows = mask_rows(result.rows, masked, policy.pii_masking)

        frozen_columns = VerificationCheck(
            name="frozen_columns", passed=result.columns == definition.columns, expected=definition.columns,
            actual=result.columns, detail="result columns match the frozen definition")
        if not frozen_columns.passed:  # schema drift: nothing below (narrative, chart) can be trusted
            raise ReportBoxError(VERIFY_FAILED, "Invariants failed; nothing delivered: frozen_columns: result "
                                                f"columns {result.columns} differ from {definition.columns}")
        label = definition.chart.x or pick_label_column(rows, result.columns)
        narrative = render(definition.narrative_template, rows=rows, columns=result.columns, params=params,
                           label_column=label)
        title = render_title(definition.title, params)
        spec = ReportSpec(title=title, summary=narrative, insights=[], chart=definition.chart,
                          table_columns=definition.table_columns, extra_charts=definition.extra_charts)
        out_dir = (self.config.path(self.config.settings.paths.exports_dir) / definition.app_id / "prod"
                   / definition.report_id / request_id)
        paths, drawn = render_charts(spec.charts, rows, out_dir, "chart", dpi=self.config.settings.delivery.chart_dpi)
        chart_path, plotted = paths[0], drawn[0]
        requirement = Requirement(request_id=request_id, app_id=definition.app_id, title=title,
                                  intent=definition.description or definition.title, limit=definition.limit,
                                  sort=definition.sort)
        checked = verify_report(spec, rows, result.columns, truncated=result.truncated, plotted=plotted,
                                extra_plotted=drawn[1:],
                                requirement=requirement, context_text=params_text(params),
                                tolerance=self.config.settings.verifier.numeric_tolerance)
        verification = VerificationResult(passed=checked.passed, checks=[frozen_columns, *checked.checks],
                                          issues=checked.issues)
        if not verification.passed:
            raise ReportBoxError(VERIFY_FAILED, "Invariants failed; nothing delivered: " + "; ".join(verification.issues))

        package = ReportPackage(
            app_id=definition.app_id, app_name=self.config.app.display_name, request_id=request_id,
            request_text=(f"Frozen from request {definition.source_request_id}, which asked: "
                          f"\"{definition.description or definition.title}\""), spec=spec, columns=result.columns, rows=rows,
            sql=definition.sql, sql_hash=definition.sql_hash, verification=verification,
            approvals=definition.approvals, chart_path=chart_path,
            extra_chart_paths=[p for p in paths[1:] if p], masked_columns=masked,
            policy_version=policy.version, parameters=params,
            report_ref=f"{definition.report_id} v{definition.version}",
            run_meta={"environment": self.config.settings.environment, "adapter": gateway.adapter_name,
                      "index_version": definition.index_version, "prompt_versions": definition.prompt_versions,
                      "llm_profiles": definition.model_versions},
        )
        delivery = self.config.settings.delivery
        files = write_outputs(package, out_dir, formats=formats or list(delivery.formats),
                              pdf_table_rows=delivery.pdf_table_rows)
        definition_sha = file_sha256(definition_path(self.reports_dir, definition.report_id, definition.version))
        audit_event(Event.PROD_RUN_COMPLETED, actor=actor, report_id=definition.report_id, version=definition.version,
                    definition_sha256=definition_sha, parameters=params, sql_hash=definition.sql_hash,
                    row_count=result.row_count, masked_columns=masked, files=files,
                    environment=self.config.settings.environment)
        log_event(Event.PROD_RUN_COMPLETED, f"{definition.report_id} v{definition.version}: {result.row_count} rows",
                  files=[f["path"] for f in files])
        return ProdRun(request_id=request_id, definition=definition, parameters=params, columns=result.columns,
                       rows=rows, narrative=narrative, verification=verification, files=files,
                       chart_path=str(chart_path or ""), chart_paths=[str(p) for p in paths if p])


def _parse_params(items: list[str]) -> dict[str, str]:
    params = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"--param must be name=value, got {item!r}")
        name, value = item.split("=", 1)
        params[name.strip()] = value.strip()
    return params


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run frozen ReportBox reports (no LLM).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list catalog reports and their parameters")
    run = sub.add_parser("run", help="run a catalog report")
    run.add_argument("report_id")
    run.add_argument("--version", help="default: the active version")
    run.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    run.add_argument("--format", action="append", choices=["pdf", "csv", "xlsx"], help="default: delivery.formats")
    args = parser.parse_args(argv)
    setup_logging()
    runner = ProdRunner()
    try:
        if args.command == "list":
            for entry in runner.catalog():
                definition = runner.load(entry["report_id"])
                params = ", ".join(f"{p.name}:{p.type}={p.default}" for p in definition.parameters) or "-"
                print(f"{entry['report_id']}  active {entry['active']}  versions {entry['versions']}\n"
                      f"    {entry['title']}\n    parameters: {params}")
            return 0
        outcome = runner.run(args.report_id, _parse_params(args.param), version=args.version, formats=args.format)
    except ReportBoxError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{outcome.definition.report_id} v{outcome.definition.version} | {len(outcome.rows)} rows | {outcome.request_id}")
    print(f"  {outcome.narrative}")
    for item in outcome.files:
        print(f"  {item['format']}: {item['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
