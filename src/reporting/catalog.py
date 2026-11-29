"""Catalog of frozen report definitions for one application.

    reports/<app>/catalog.yaml                              active-version pointers + SHA-256 per version
    reports/<app>/<report_id>/<version>/definition.yaml     immutable (written once, never edited)

Rollback = point ``active`` at an earlier version (``python -m src.tools.report_catalog activate``);
definition files are never changed. A definition whose bytes differ from the SHA-256 recorded
at freeze time is refused (RB-PROD-002).
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ..contracts import ReportDefinition
from ..observability import ReportBoxError
from ..observability.errors import PROD_NOT_FOUND, PROD_TAMPERED

CATALOG = "catalog.yaml"
DEFINITION = "definition.yaml"


def app_reports_dir(config: Any) -> Path:
    return config.path(config.settings.paths.reports_dir) / config.app.app_id


def definition_path(directory: Path, report_id: str, version: str) -> Path:
    return directory / report_id / version / DEFINITION


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_catalog(directory: Path) -> dict:
    path = directory / CATALOG
    if not path.exists():
        return {"reports": {}}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.setdefault("reports", {})
    return data


def write_catalog(directory: Path, data: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / f".{CATALOG}.tmp"
    tmp.write_text("# Managed by ReportBox (freeze_report / report_catalog). Rollback = change `active`.\n"
                   + yaml.safe_dump(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, directory / CATALOG)  # atomic: readers see the old or the new catalog, never half


def next_version(directory: Path, report_id: str) -> str:
    versions = read_catalog(directory)["reports"].get(report_id, {}).get("versions", {})
    major = max((int(v.split(".")[0]) for v in versions), default=0)
    return f"{major + 1}.0.0"


def write_definition(directory: Path, definition: ReportDefinition, *, activate: bool) -> Path:
    path = definition_path(directory, definition.report_id, definition.version)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(definition.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=120)
    with path.open("x", encoding="utf-8") as handle:  # "x": an existing version is never overwritten
        handle.write(text)
    catalog = read_catalog(directory)
    entry = catalog["reports"].setdefault(definition.report_id, {"active": None, "versions": {}})
    entry["versions"][definition.version] = {
        "sha256": file_sha256(path), "title": definition.title,
        "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "frozen_by": definition.frozen_by,
    }
    if activate or not entry.get("active"):
        entry["active"] = definition.version
    write_catalog(directory, catalog)
    return path


def activate(directory: Path, report_id: str, version: str) -> str:
    """Point the report at an existing version; returns the previously active version."""
    catalog = read_catalog(directory)
    entry = catalog["reports"].get(report_id)
    if entry is None or version not in entry.get("versions", {}):
        raise ReportBoxError(PROD_NOT_FOUND, f"Report {report_id} has no version {version}")
    load_definition(directory, report_id, version)  # refuse to activate a modified file
    previous = entry.get("active")
    entry["active"] = version
    write_catalog(directory, catalog)
    return previous


def list_reports(directory: Path) -> list[dict]:
    rows = []
    for report_id, entry in sorted(read_catalog(directory)["reports"].items()):
        active = entry.get("active")
        info = entry.get("versions", {}).get(active, {})
        rows.append({"report_id": report_id, "active": active, "title": info.get("title", ""),
                     "versions": sorted(entry.get("versions", {}))})
    return rows


def load_definition(directory: Path, report_id: str, version: str | None = None) -> ReportDefinition:
    entry = read_catalog(directory)["reports"].get(report_id)
    if entry is None:
        raise ReportBoxError(PROD_NOT_FOUND, f"Report {report_id} is not in the catalog")
    version = version or entry.get("active")
    record = entry.get("versions", {}).get(version or "")
    path = definition_path(directory, report_id, version or "")
    if record is None or not path.exists():
        raise ReportBoxError(PROD_NOT_FOUND, f"Report {report_id} version {version} not found")
    actual = file_sha256(path)
    if actual != record["sha256"]:
        raise ReportBoxError(PROD_TAMPERED, f"{path} was modified after it was frozen",
                             expected=record["sha256"][:12], actual=actual[:12])
    definition = ReportDefinition.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if definition.report_id != report_id or definition.version != version:
        raise ReportBoxError(PROD_TAMPERED, f"{path} does not hold {report_id} {version}")
    return definition
