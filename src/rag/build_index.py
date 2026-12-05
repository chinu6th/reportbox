"""Offline knowledge-index builder (P4). Run outside the application, ad hoc.

    python -m src.rag.build_index                 # build a new version from knowledge/<app>/ and activate it
    python -m src.rag.build_index --no-activate   # build only
    python -m src.rag.build_index --list          # show versions
    python -m src.rag.build_index --activate v20261129T101500   # switch / roll back
    python -m src.rag.build_index --app other_app # another application profile

Each build creates a NEW collection; existing versions are never modified. Smoke
queries must pass before a version becomes active. The running app keeps the version it
loaded at startup; a new active version takes effect after an app restart.
This module is the only place that writes to the vector store.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ..config import get_config
from ..observability import Event, ReportBoxError, log_event, setup_logging
from ..observability.errors import RAG_BUILD, RAG_SMOKE, RAG_VERSION
from .chunker import get_tokenizer
from .retriever import search_collection
from .sources import load_knowledge
from .store import chroma_client, manifest_path, read_manifest, version_entry

ADD_BATCH = 500


def _write_manifest(config: Any, manifest: dict[str, Any]) -> None:
    path = manifest_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)  # atomic: readers never see a half-written manifest


def _new_version(manifest: dict[str, Any]) -> str:
    base = f"v{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
    existing = {v["version"] for v in manifest.get("versions", [])}
    version, n = base, 2
    while version in existing:
        version, n = f"{base}-{n}", n + 1
    return version


def run_smoke(collection: Any, embedder: Any, smoke_file: Path, rag: Any) -> dict[str, Any]:
    if not smoke_file.exists():
        return {"passed": True, "results": [], "note": "no smoke_queries.yaml"}
    queries = (yaml.safe_load(smoke_file.read_text(encoding="utf-8")) or {}).get("queries") or []
    results = []
    for item in queries:
        found = search_collection(collection, embedder, item["query"], candidate_k=rag.candidate_k,
                                  top_k=rag.top_k, weights=rag.rerank_weights)
        combined = "\n".join(c.text for c in found).lower()
        missing = [term for term in item.get("expect", []) if term.lower() not in combined]
        results.append({"query": item["query"], "passed": not missing, "missing": missing,
                        "top": [[c.id, round(c.score, 3)] for c in found]})
    return {"passed": all(r["passed"] for r in results), "results": results}


def _prune(config: Any, manifest: dict[str, Any], client: Any) -> list[str]:
    keep = config.settings.rag.keep_versions
    versions = manifest.get("versions", [])
    newest = {v["version"] for v in versions[-keep:]}
    removed = []
    for entry in list(versions):
        if entry["version"] in newest or entry["version"] == manifest.get("active_version"):
            continue
        try:
            client.delete_collection(entry["collection"])
        except Exception:
            pass  # already gone
        versions.remove(entry)
        removed.append(entry["version"])
    return removed


def build(config: Any = None, *, activate: bool = True, embedder: Any = None) -> dict[str, Any]:
    config = config or get_config()
    rag = config.settings.rag
    knowledge_dir = config.path(config.app.knowledge_dir)
    loaded = load_knowledge(knowledge_dir, config.root, rag.chunk_tokens, rag.chunk_overlap)
    if embedder is None:
        from ..llm.embeddings import get_embedder

        embedder = get_embedder(config)
    vectors = embedder.embed([chunk.text for chunk in loaded.chunks])
    if len(vectors) != len(loaded.chunks):
        raise ReportBoxError(RAG_BUILD, "Embedding count does not match chunk count")

    manifest = read_manifest(config) or {"app_id": config.app.app_id, "active_version": None, "versions": []}
    version = _new_version(manifest)
    collection_name = f"{config.app.rag_collection}__{version}"
    client = chroma_client(config)
    collection = client.create_collection(
        collection_name, embedding_function=None,
        metadata={"hnsw:space": "cosine", "rb_app": config.app.app_id, "rb_version": version},
    )
    for start in range(0, len(loaded.chunks), ADD_BATCH):
        batch = loaded.chunks[start:start + ADD_BATCH]
        collection.add(
            ids=[c.id for c in batch], embeddings=vectors[start:start + ADD_BATCH],
            documents=[c.text for c in batch], metadatas=[c.metadata() for c in batch],
        )

    smoke = run_smoke(collection, embedder, knowledge_dir / "smoke_queries.yaml", rag)
    entry = {
        "version": version,
        "collection": collection_name,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "ok" if smoke["passed"] else "smoke_failed",
        "embedding": {"provider": embedder.provider, "model": embedder.model, "dimensions": len(vectors[0])},
        "chunking": {"chunk_tokens": rag.chunk_tokens, "chunk_overlap": rag.chunk_overlap,
                     "tokenizer": get_tokenizer().name},
        "chunk_count": len(loaded.chunks),
        "doc_types": dict(Counter(c.doc_type for c in loaded.chunks)),
        "sources": loaded.sources,
        "warnings": loaded.warnings,
        "smoke": smoke,
    }
    manifest["versions"].append(entry)
    if smoke["passed"] and activate:
        manifest["active_version"] = version
    entry["pruned"] = _prune(config, manifest, client)
    _write_manifest(config, manifest)
    log_event(Event.RAG_INDEX_BUILT, f"index {version} built ({len(loaded.chunks)} chunks)",
              outcome="ok" if smoke["passed"] else "fail", index_version=version,
              activated=manifest["active_version"] == version, smoke_passed=smoke["passed"])
    if not smoke["passed"]:
        failed = [r["query"] for r in smoke["results"] if not r["passed"]]
        raise ReportBoxError(RAG_SMOKE, f"Smoke queries failed for {version}: {failed}; "
                                        f"active version stays {manifest['active_version']}", version=version)
    return entry


def activate(version: str, config: Any = None, *, force: bool = False) -> None:
    config = config or get_config()
    manifest = read_manifest(config)
    entry = version_entry(manifest or {}, version)
    if entry is None:
        raise ReportBoxError(RAG_VERSION, f"Index version {version} not found")
    if entry["status"] != "ok" and not force:
        raise ReportBoxError(RAG_SMOKE, f"Version {version} failed its smoke test; use --force to activate anyway")
    previous = manifest["active_version"]
    manifest["active_version"] = version
    _write_manifest(config, manifest)
    log_event(Event.RAG_INDEX_ACTIVATED, f"active index {previous} -> {version}",
              index_version=version, previous_version=previous, forced=force)


def describe(config: Any = None) -> str:
    config = config or get_config()
    manifest = read_manifest(config)
    if not manifest:
        return f"No index for app '{config.app.app_id}' yet."
    lines = [f"App {config.app.app_id}: active version {manifest['active_version']}"]
    for v in manifest["versions"]:
        marker = "*" if v["version"] == manifest["active_version"] else " "
        lines.append(f" {marker} {v['version']}  {v['status']:<12} {v['chunk_count']:>4} chunks  "
                     f"{v['embedding']['provider']}:{v['embedding']['model']}  built {v['built_at']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or manage the offline knowledge index.")
    parser.add_argument("--app", help="application profile (default: settings.active_app)")
    parser.add_argument("--list", action="store_true", help="list index versions")
    parser.add_argument("--activate", metavar="VERSION", help="make an existing version active")
    parser.add_argument("--no-activate", action="store_true", help="build without activating")
    parser.add_argument("--force", action="store_true", help="with --activate: allow a smoke-failed version")
    args = parser.parse_args(argv)

    try:
        config = get_config(args.app)
        setup_logging(config)
        if args.list:
            print(describe(config))
        elif args.activate:
            activate(args.activate, config, force=args.force)
            print(f"Active version is now {args.activate}. Restart the app to use it.")
        else:
            entry = build(config, activate=not args.no_activate)
            print(f"Built {entry['version']}: {entry['chunk_count']} chunks {entry['doc_types']}")
            for result in entry["smoke"]["results"]:
                print(f"  smoke {'ok  ' if result['passed'] else 'FAIL'} {result['query']}  top={result['top']}")
            for warning in entry["warnings"]:
                print(f"  warning: {warning}")
            print(describe(config))
            print("Restart the app to use a newly activated version.")
    except ReportBoxError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
