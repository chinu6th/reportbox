"""Read-only, version-pinned retrieval (P4).

At first use the retriever reads the manifest, opens the ACTIVE index version and
keeps it for the life of the process. Rebuilding or switching versions offline
takes effect only after a restart. There is no write path in this module.
"""
from __future__ import annotations

from typing import Any

from ..config import get_config
from ..contracts import Evidence
from ..observability import Event, ReportBoxError, log_event
from ..observability.errors import RAG_MODEL_MISMATCH, RAG_NO_INDEX
from .reranker import Candidate, rerank
from .sources import file_hashes
from .store import chroma_client, read_manifest, version_entry

BUILD_HINT = "python -m src.rag.build_index"


def search_collection(collection: Any, embedder: Any, query: str, *, candidate_k: int, top_k: int, weights: Any) -> list[Candidate]:
    count = collection.count()
    if count == 0:
        return []
    vector = embedder.embed([query])[0]
    result = collection.query(
        query_embeddings=[vector], n_results=min(candidate_k, count),
        include=["documents", "metadatas", "distances"],
    )
    candidates = [
        Candidate(id=cid, text=text, metadata=meta or {}, vector_score=max(0.0, 1.0 - float(distance)))
        for cid, text, meta, distance in zip(result["ids"][0], result["documents"][0],
                                             result["metadatas"][0], result["distances"][0])
    ]
    return rerank(query, candidates, weights)[:top_k]


class Retriever:
    def __init__(self, config: Any = None, embedder: Any = None) -> None:
        self.config = config or get_config()
        manifest = read_manifest(self.config)
        active = (manifest or {}).get("active_version")
        if not manifest or not active:
            raise ReportBoxError(RAG_NO_INDEX, f"No active knowledge index for app '{self.config.app.app_id}'. "
                                               f"Build it offline: {BUILD_HINT}")
        self.entry = version_entry(manifest, active)
        if self.entry is None:
            raise ReportBoxError(RAG_NO_INDEX, f"Active index version {active} is missing from the manifest")
        expected = self.config.llm.embeddings
        built = self.entry["embedding"]
        if (built["provider"], built["model"]) != (expected.provider, expected.model):
            raise ReportBoxError(
                RAG_MODEL_MISMATCH,
                f"Index {active} was built with {built['provider']}:{built['model']} but config uses "
                f"{expected.provider}:{expected.model}. Rebuild offline: {BUILD_HINT}",
            )
        try:
            self._collection = chroma_client(self.config).get_collection(self.entry["collection"], embedding_function=None)
        except Exception as error:
            raise ReportBoxError(RAG_NO_INDEX, f"Index collection {self.entry['collection']} cannot be opened: {error}") from None
        if embedder is None:
            from ..llm.embeddings import get_embedder

            embedder = get_embedder(self.config)
        self.embedder = embedder
        stale = self.stale_sources()
        log_event(
            Event.RAG_INDEX_LOADED, f"index {active} loaded ({self.entry['chunk_count']} chunks)",
            outcome="warn" if stale else "ok", index_version=active, chunks=self.entry["chunk_count"],
            built_at=self.entry["built_at"], stale_sources=stale,
        )

    @property
    def index_version(self) -> str:
        return self.entry["version"]

    def info(self) -> dict[str, Any]:
        return {key: self.entry[key] for key in ("version", "built_at", "chunk_count", "embedding", "chunking", "sources", "doc_types")} | {
            "stale_sources": self.stale_sources()
        }

    def stale_sources(self) -> list[str]:
        """Knowledge files changed, added or removed since this index version was built."""
        knowledge_dir = self.config.path(self.config.app.knowledge_dir)
        current = file_hashes(knowledge_dir, self.config.root)
        indexed = {s["path"]: s["sha256"] for s in self.entry.get("sources", [])}
        return sorted(p for p in set(current) | set(indexed) if current.get(p) != indexed.get(p))

    def search(self, query: str, top_k: int | None = None) -> list[Evidence]:
        rag = self.config.settings.rag
        found = search_collection(self._collection, self.embedder, query, candidate_k=rag.candidate_k,
                                  top_k=top_k or rag.top_k, weights=rag.rerank_weights)
        evidence = [
            Evidence(
                source_id=c.id, doc_type=str(c.metadata.get("doc_type", "")),
                table=c.metadata.get("table") or None, column=c.metadata.get("column") or None,
                index_version=self.index_version, text=c.text, score=round(c.score, 4),
            )
            for c in found
        ]
        log_event(Event.RAG_RETRIEVED, f"{len(evidence)} evidence chunks", index_version=self.index_version,
                  query_chars=len(query), evidence=[(e.source_id, e.score) for e in evidence])
        return evidence


_retriever: Retriever | None = None


def get_retriever() -> Retriever:
    """Process-wide retriever, pinned to the index version active at first use."""
    global _retriever
    if _retriever is None:
        _retriever = Retriever()
    return _retriever


def reset_retriever() -> None:
    global _retriever
    _retriever = None
