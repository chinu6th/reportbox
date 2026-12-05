"""Locations and read-only helpers for an application's versioned vector store.

Layout:  <vector_store_dir>/<app_id>/chroma/          ChromaDB files (one collection per version)
         <vector_store_dir>/<app_id>/manifest.json    versions, active version, sources, smoke results
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..observability.errors import RAG_BUILD, ReportBoxError


def store_dir(config: Any) -> Path:
    return config.path(config.settings.paths.vector_store_dir) / config.app.app_id


def manifest_path(config: Any) -> Path:
    return store_dir(config) / "manifest.json"


def read_manifest(config: Any) -> dict[str, Any] | None:
    path = manifest_path(config)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ReportBoxError(RAG_BUILD, f"Index manifest is corrupted: {error}", file=str(path)) from None


def version_entry(manifest: dict[str, Any], version: str) -> dict[str, Any] | None:
    return next((v for v in manifest.get("versions", []) if v["version"] == version), None)


def chroma_client(config: Any):
    import chromadb
    from chromadb.config import Settings

    path = store_dir(config) / "chroma"
    path.mkdir(parents=True, exist_ok=True)
    # Telemetry off: no usage data leaves the machine.
    return chromadb.PersistentClient(path=str(path), settings=Settings(anonymized_telemetry=False))
