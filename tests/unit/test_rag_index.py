"""Offline index builder, version pinning, smoke tests, retrieval and context (P4)."""
import shutil

import pytest
import yaml

from src.config import ROOT, load_config, reset_config
from src.contracts import Evidence, Requirement
from src.observability import ReportBoxError
from src.rag import build_context, render_context
from src.rag.build_index import activate, build, describe
from src.rag.chunker import section_chunks, token_chunks
from src.rag.reranker import Candidate, rerank
from src.rag.retriever import Retriever
from src.rag.sources import load_knowledge
from src.rag.store import read_manifest
from tests.fakes import HashEmbedder, pb_catalog

KNOWLEDGE = ROOT / "knowledge" / "private_banking"


@pytest.fixture
def rag_env(config_dir, edit_yaml, tmp_path, monkeypatch):
    """Hash embeddings, a private vector store and a private copy of the knowledge folder."""
    def llm(data):
        data["providers"]["hash"] = {}
        data["embeddings"] = {"provider": "hash", "model": "hash-512"}

    edit_yaml(config_dir / "llm.yaml", llm)
    knowledge = tmp_path / "knowledge"
    shutil.copytree(KNOWLEDGE, knowledge)
    monkeypatch.setenv("RB__SETTINGS__PATHS__VECTOR_STORE_DIR", str(tmp_path / "vs"))
    monkeypatch.setenv("RB__APP__KNOWLEDGE_DIR", str(knowledge))
    reset_config()
    return knowledge


def test_knowledge_loads_structured_chunks():
    loaded = load_knowledge(KNOWLEDGE, ROOT, 200, 50)
    types = {c.doc_type for c in loaded.chunks}
    assert {"table", "column", "glossary", "sample_query", "metric", "data_model"} <= types
    aum = next(c for c in loaded.chunks if c.id == "column:public.fact_portfolio.aum_value")
    assert "never SUM across dates" in aum.text and aum.table == "public.fact_portfolio"
    assert "public.fact_portfolio" in aum.tables
    names = next(c for c in loaded.chunks if c.id == "column:public.dim_customer.name")
    assert "PII" in names.text and "Allowed values" not in names.text
    best = next(c for c in loaded.chunks if c.id == "glossary:best_customers")
    assert best.ambiguous
    assert all(s["path"].startswith("knowledge/") for s in loaded.sources)
    assert not any("policy.yaml" in s["path"] for s in loaded.sources)


def test_chunking_respects_size_overlap_and_headings():
    text = " ".join(f"word{i}" for i in range(500))
    chunks = token_chunks(text, 100, 20)
    assert len(chunks) > 3 and all(len(c.split()) <= 100 for c in chunks)
    parts = section_chunks("# Doc\n## A\nalpha text\n## B\nbeta text", 200, 50)
    assert parts == [("Doc > A", "Doc > A\nalpha text"), ("Doc > B", "Doc > B\nbeta text")]


def test_reranker_rewards_column_match():
    weights = load_config().settings.rag.rerank_weights
    candidates = [
        Candidate("a", "Column x.revenue", {"column": "revenue"}, 0.50),
        Candidate("b", "Column x.aum_value AUM", {"column": "aum_value"}, 0.48),
    ]
    assert rerank("top customers by AUM value", candidates, weights)[0].id == "b"


def test_build_activate_and_smoke(rag_env):
    config = load_config()
    entry = build(config, embedder=HashEmbedder())
    manifest = read_manifest(config)
    assert manifest["active_version"] == entry["version"]
    assert entry["status"] == "ok" and entry["smoke"]["passed"]
    assert entry["embedding"] == {"provider": "hash", "model": "hash-512", "dimensions": 512}
    assert entry["chunk_count"] == sum(s["chunks"] for s in entry["sources"])
    assert "data_dictionary.yaml status" in " ".join(entry["warnings"])
    assert entry["version"] in describe(config)


def test_exit_gate_query_finds_aum_and_customer(rag_env):
    config = load_config()
    build(config, embedder=HashEmbedder())
    evidence = Retriever(config, embedder=HashEmbedder()).search("Top 10 customers whose AUM > 10M")
    assert len(evidence) == config.settings.rag.top_k
    combined = " ".join(e.text for e in evidence)
    assert "aum_value" in combined and "dim_customer" in combined
    assert all(e.index_version for e in evidence)
    assert [e.score for e in evidence] == sorted((e.score for e in evidence), reverse=True)


def test_running_retriever_stays_pinned_to_its_version(rag_env):
    config = load_config()
    first = build(config, embedder=HashEmbedder())["version"]
    running = Retriever(config, embedder=HashEmbedder())
    second = build(config, embedder=HashEmbedder())["version"]
    assert first != second
    assert read_manifest(config)["active_version"] == second
    assert running.index_version == first                      # no hot reload
    assert running.search("monthly revenue")[0].index_version == first
    assert Retriever(config, embedder=HashEmbedder()).index_version == second  # after restart


def test_no_activate_and_rollback(rag_env):
    config = load_config()
    first = build(config, embedder=HashEmbedder())["version"]
    second = build(config, activate=False, embedder=HashEmbedder())["version"]
    assert read_manifest(config)["active_version"] == first
    activate(second, config)
    assert read_manifest(config)["active_version"] == second
    activate(first, config)
    assert read_manifest(config)["active_version"] == first
    with pytest.raises(ReportBoxError) as error:
        activate("v0", config)
    assert error.value.code == "RB-RAG-005"


def test_failed_smoke_keeps_previous_version(rag_env):
    config = load_config()
    good = build(config, embedder=HashEmbedder())["version"]
    (rag_env / "smoke_queries.yaml").write_text(
        yaml.safe_dump({"queries": [{"query": "AUM", "expect": ["no_such_term_anywhere"]}]}), encoding="utf-8")
    with pytest.raises(ReportBoxError) as error:
        build(config, embedder=HashEmbedder())
    assert error.value.code == "RB-RAG-004"
    manifest = read_manifest(config)
    assert manifest["active_version"] == good
    assert manifest["versions"][-1]["status"] == "smoke_failed"
    with pytest.raises(ReportBoxError):
        activate(manifest["versions"][-1]["version"], config)


def test_old_versions_are_pruned(rag_env, monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__RAG__KEEP_VERSIONS", "2")
    config = load_config()
    versions = [build(config, embedder=HashEmbedder())["version"] for _ in range(3)]
    kept = [v["version"] for v in read_manifest(config)["versions"]]
    assert kept == versions[1:]


def test_retriever_errors(rag_env, config_dir, edit_yaml):
    with pytest.raises(ReportBoxError) as error:
        Retriever(load_config(), embedder=HashEmbedder())
    assert error.value.code == "RB-RAG-001"

    build(load_config(), embedder=HashEmbedder())
    edit_yaml(config_dir / "llm.yaml", lambda d: d["embeddings"].update({"model": "hash-1024"}))
    with pytest.raises(ReportBoxError) as error:
        Retriever(load_config(), embedder=HashEmbedder())
    assert error.value.code == "RB-RAG-002"


def test_changed_knowledge_is_reported_as_stale(rag_env):
    config = load_config()
    build(config, embedder=HashEmbedder())
    retriever = Retriever(config, embedder=HashEmbedder())
    assert retriever.stale_sources() == []
    (rag_env / "metrics.md").write_text("# changed\n", encoding="utf-8")
    assert [p.endswith("metrics.md") for p in retriever.stale_sources()] == [True]


def _evidence(source_id, text, score, table=None, doc_type="column"):
    return Evidence(source_id=source_id, doc_type=doc_type, table=table, index_version="v1", text=text, score=score)


def _requirement():
    return Requirement(request_id="RB-T", app_id="private_banking", title="t", intent="i")


def test_context_selects_tables_joins_and_reports_conflicts():
    evidence = [
        _evidence("column:aum", "Column public.dim_customer.segment", 0.8, "public.dim_customer"),
        _evidence("column:region", "Column public.dim_relationship_manager.region", 0.7, "public.dim_relationship_manager"),
        _evidence("glossary:best_customers", "Business term: best\nDefinition: AMBIGUOUS - ask", 0.6, doc_type="glossary"),
    ]
    context = build_context(_requirement(), evidence, pb_catalog(), dialect="postgresql",
                            policy_version="p1", max_tokens=3000, min_score=0.3)
    tables = {t.name for t in context.tables}
    assert {"dim_customer", "dim_relationship_manager", "fact_portfolio"} <= tables  # fact added to join the dims
    assert {fk.ref_table for fk in context.foreign_keys} >= {"dim_customer", "dim_relationship_manager"}
    assert any("needs clarification" in c for c in context.conflicts)
    text = render_context(context)
    assert "JOINS (foreign keys):" in text and "[column:aum | column | score 0.80 | index v1]" in text


def test_context_flags_weak_evidence_and_respects_budget():
    weak = [_evidence(f"c{i}", "Column public.dim_product.issuer " + "padding " * 80, 0.1, "public.dim_product")
            for i in range(10)]
    context = build_context(_requirement(), weak, pb_catalog(), dialect="postgresql",
                            policy_version="p1", max_tokens=600, min_score=0.3)
    assert any(c.startswith("weak evidence") for c in context.conflicts)
    assert context.truncated and len(context.evidence) < 10 and context.token_budget_used <= 600


def test_ambiguous_term_is_ignored_when_measure_is_known_but_undefined_metric_always_flags():
    best = _evidence("glossary:best_customers", "Business term: best\nDefinition: AMBIGUOUS - ask", 0.6, doc_type="glossary")
    undefined = _evidence("glossary:profitability", "Business term: profitability\nDefinition: NOT DEFINED - ask", 0.6,
                          doc_type="glossary")
    explicit = Requirement(request_id="RB-T", app_id="private_banking", title="t", intent="top customers by AUM",
                           measures=["AUM"])
    context = build_context(explicit, [best, undefined], pb_catalog(), dialect="postgresql",
                            policy_version="p1", max_tokens=3000, min_score=0.3)
    assert not any("best_customers" in c for c in context.conflicts)
    assert any("profitability" in c for c in context.conflicts)


def test_small_catalogs_go_into_the_context_whole():
    evidence = [Evidence(source_id="c", doc_type="column", table="public.fact_portfolio", column="aum_value",
                         index_version="v", text="aum_value: AUM balance", score=0.8)]
    narrow = build_context(_requirement(), evidence, pb_catalog(), dialect="postgresql", policy_version="p",
                           max_tokens=5000, min_score=0.3)
    whole = build_context(_requirement(), evidence, pb_catalog(), dialect="postgresql", policy_version="p",
                          max_tokens=5000, min_score=0.3, full_schema_max_tables=12)
    assert len(whole.tables) == len(pb_catalog().tables) > len(narrow.tables)


def test_tables_matching_the_requested_terms_are_added():
    from src.contracts import Requirement

    requirement = Requirement(request_id="r", app_id="a", title="t", intent="AUM by account currency",
                              measures=["AUM"], dimensions=["account currency", "total value"])
    evidence = [Evidence(source_id="c", doc_type="column", table="public.fact_portfolio", column="aum_value",
                         index_version="v", text="aum_value: AUM balance", score=0.8)]
    context = build_context(requirement, evidence, pb_catalog(), dialect="postgresql", policy_version="p",
                            max_tokens=5000, min_score=0.3)
    names = {t.name for t in context.tables}
    assert "dim_account" in names              # "currency" matches dim_account.currency
    assert "dim_product" not in names          # generic words ("total", "value") match nothing
