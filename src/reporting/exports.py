"""Delivery: PDF / CSV / XLSX with unique file names, behind a hard gate.

A report is delivered only when (1) it passed verification, (2) the SQL that
produced the data was approved with a matching hash, and (3) the report approval
matches the fingerprint of the exact spec + SQL + data being exported.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..contracts import Approval, ReportSpec, VerificationResult, report_hash
from ..observability import ReportBoxError
from ..observability.errors import (
    APPROVAL_HASH,
    APPROVAL_MISSING,
    APPROVAL_REPORT,
    DELIVERY_FAILED,
    VERIFY_BLOCKED,
)


@dataclass
class ReportPackage:
    app_id: str
    app_name: str
    request_id: str
    request_text: str
    spec: ReportSpec
    columns: list[str]
    rows: list[dict]
    sql: str
    sql_hash: str
    verification: VerificationResult
    approvals: list[Approval]
    run_meta: dict = field(default_factory=dict)
    chart_path: Path | None = None
    extra_chart_paths: list[Path] = field(default_factory=list)   # further views, after the main chart
    masked_columns: list[str] = field(default_factory=list)
    policy_version: str = ""
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    # what freezing needs later (Phase 6); PROD runs also fill parameters / report_ref
    limit: int | None = None
    sort: list[dict] = field(default_factory=list)
    catalog_hash: str = ""
    dialect: str = ""
    parameters: dict = field(default_factory=dict)
    report_ref: str = ""            # e.g. "top_items_report v1.0.0" for a frozen PROD run

    @property
    def report_hash(self) -> str:
        return report_hash(self.spec.model_dump(mode="json"), self.sql_hash, self.rows)

    @property
    def rows_hash(self) -> str:
        return rows_fingerprint(self.rows)

    def manifest(self, files: list[dict]) -> dict:
        """Everything needed to freeze this delivery later, without the data rows."""
        return {
            "app_id": self.app_id, "request_id": self.request_id, "request_text": self.request_text,
            "spec": self.spec.model_dump(mode="json"), "columns": self.columns, "row_count": len(self.rows),
            "rows_hash": self.rows_hash, "sql": self.sql, "sql_hash": self.sql_hash,
            "report_hash": self.report_hash, "verification_passed": self.verification.passed,
            "approvals": [a.model_dump(mode="json") for a in self.approvals], "run_meta": self.run_meta,
            "masked_columns": self.masked_columns, "policy_version": self.policy_version, "limit": self.limit,
            "sort": self.sort, "catalog_hash": self.catalog_hash, "dialect": self.dialect,
            "generated_at": self.generated_at.isoformat(), "files": files,
        }


def rows_fingerprint(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def check_delivery_gate(package: ReportPackage) -> None:
    if not package.verification.passed:
        raise ReportBoxError(VERIFY_BLOCKED, "Delivery blocked: the report did not pass verification",
                             issues=package.verification.issues)
    sql_approvals = [a for a in package.approvals if a.kind == "sql" and a.decision == "approve"]
    if not sql_approvals:
        raise ReportBoxError(APPROVAL_MISSING, "Delivery blocked: the SQL was never approved")
    if sql_approvals[-1].artifact_hash != package.sql_hash:
        raise ReportBoxError(APPROVAL_HASH, "Delivery blocked: the SQL differs from the approved SQL")
    report_approvals = [a for a in package.approvals if a.kind == "report" and a.decision == "approve"]
    if not report_approvals or report_approvals[-1].artifact_hash != package.report_hash:
        raise ReportBoxError(APPROVAL_REPORT, "Delivery blocked: this exact report (spec, SQL and data) was not approved")


def slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:limit].strip("_") or "report"


def unique_path(directory: Path, stem: str, extension: str) -> Path:
    path = directory / f"{stem}.{extension}"
    n = 2
    while path.exists():
        path = directory / f"{stem}-{n}.{extension}"
        n += 1
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_csv(package: ReportPackage, path: Path) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=package.columns or ["value"], extrasaction="ignore")
        writer.writeheader()
        writer.writerows(package.rows)
    return path


def write_xlsx(package: ReportPackage, path: Path) -> Path:
    import pandas as pd

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        pd.DataFrame(package.rows, columns=package.columns).to_excel(writer, sheet_name="data", index=False)
        meta = [("title", package.spec.title), ("request_id", package.request_id), ("sql_hash", package.sql_hash),
                ("report_hash", package.report_hash), ("policy", package.policy_version),
                ("masked_columns", ", ".join(package.masked_columns)), ("sql", package.sql)]
        pd.DataFrame(meta, columns=["field", "value"]).to_excel(writer, sheet_name="provenance", index=False)
    return path


MANIFEST = "report_package.json"


def write_outputs(package: ReportPackage, directory: Path, *, formats: list[str], pdf_table_rows: int = 50) -> list[dict]:
    """Write the requested formats (no gate; callers decide what makes a run deliverable)."""
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{slug(package.spec.title)}_{package.request_id}_{package.generated_at:%Y%m%dT%H%M%S}"
    files = []
    try:
        for fmt in formats:
            path = unique_path(directory, stem, fmt)
            if fmt == "pdf":
                from .pdf import build_pdf

                build_pdf(package, path, table_rows=pdf_table_rows)
            elif fmt == "csv":
                write_csv(package, path)
            elif fmt == "xlsx":
                write_xlsx(package, path)
            else:
                raise ValueError(f"unknown format {fmt}")
            files.append({"format": fmt, "path": str(path), "sha256": _sha256(path), "bytes": path.stat().st_size})
    except ReportBoxError:
        raise
    except Exception as error:  # noqa: BLE001 - any writer failure becomes one coded error
        raise ReportBoxError(DELIVERY_FAILED, f"Export failed: {error}") from error
    return files


def deliver(package: ReportPackage, directory: Path, *, formats: list[str], pdf_table_rows: int = 50) -> list[dict]:
    """Authoring delivery: gate, then files, then the manifest that freezing reads.
    Returns [{format, path, sha256, bytes}]."""
    check_delivery_gate(package)
    files = write_outputs(package, directory, formats=formats, pdf_table_rows=pdf_table_rows)
    (directory / MANIFEST).write_text(json.dumps(package.manifest(files), indent=2, default=str), encoding="utf-8")
    return files
