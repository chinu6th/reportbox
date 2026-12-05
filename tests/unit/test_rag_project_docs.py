"""Every project document placed in the knowledge folder grounds the answers: mapping and lineage sheets,
architecture documents (Word, PDF, Markdown), data dictionaries and document links, in subfolders too."""
import shutil

import yaml

from src.config import ROOT, load_config
from src.rag.build_index import build
from src.rag.retriever import Retriever
from src.rag.sources import doc_type_of, file_hashes, load_knowledge
from tests.fakes import HashEmbedder
from tests.unit.test_rag_index import rag_env  # noqa: F401  (fixture)


def project_docs(folder):
    """A knowledge folder with one document of each kind, as a project team would place them."""
    (folder / "mapping").mkdir(parents=True)
    (folder / "mapping" / "source_to_target_mapping.csv").write_text(
        "Source system,Source field,Target table,Target column,Rule\n"
        "ERP,ORD_AMT,sales.fact_orders,order_amount,cast to decimal(18;2)\n"
        "ERP,ORD_DT,sales.fact_orders,order_date,parse yyyymmdd\n\n", encoding="utf-8")

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Lineage"
    sheet.append(["Target column", "Derived from", "Job", "Refresh"])
    sheet.append(["sales.fact_orders.order_amount", "erp.orders.ORD_AMT", "load_orders_daily", "daily 02:00"])
    (folder / "lineage").mkdir()
    book.save(folder / "lineage" / "orders_lineage.xlsx")

    from docx import Document

    document = Document()
    document.add_heading("Solution architecture", 1)
    document.add_paragraph("The warehouse is loaded nightly from the ERP through a staging schema.")
    document.add_heading("Reporting layer", 2)
    document.add_paragraph("Reports read only the curated sales schema through a read-only role.")
    (folder / "architecture").mkdir()
    document.save(folder / "architecture" / "solution_architecture.docx")

    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(str(folder / "architecture" / "data_flow.pdf"))
    pdf.drawString(72, 720, "Data flow: ERP -> staging -> curated sales schema -> reports.")
    pdf.save()
    (folder / "architecture" / "broken.pdf").write_bytes(b"%PDF-1.4 not really a pdf")

    (folder / "links.yaml").write_text(yaml.safe_dump({"links": [
        {"title": "Data lineage portal", "url": "https://wiki.example.org/lineage",
         "description": "Column-level lineage for every warehouse table."},
        {"title": "Architecture decision records", "url": "https://wiki.example.org/adr", "kind": "architecture"},
    ]}), encoding="utf-8")
    (folder / "notes.bin").write_bytes(b"\x00\x01")
    (folder / "~$solution_architecture.docx").write_bytes(b"lock file")  # Office lock files are ignored
    return folder


def test_project_documents_in_subfolders_become_typed_chunks(tmp_path):
    folder = project_docs(tmp_path / "knowledge")
    loaded = load_knowledge(folder, tmp_path, 200, 50)
    by_type = {}
    for chunk in loaded.chunks:
        by_type.setdefault(chunk.doc_type, []).append(chunk)

    mapping = by_type["mapping"]
    assert len(mapping) == 2  # one chunk per row, blank rows skipped
    assert mapping[0].text.startswith("Mapping (source_to_target_mapping.csv, sheet source_to_target_mapping, row 2)")
    assert "Source field: ORD_AMT; Target table: sales.fact_orders; Target column: order_amount" in mapping[0].text
    lineage = by_type["lineage"]
    assert len(lineage) == 1 and "Derived from: erp.orders.ORD_AMT" in lineage[0].text
    assert lineage[0].id == "lineage:lineage/orders_lineage:Lineage:2"

    architecture = by_type["architecture"]
    text = " ".join(c.text for c in architecture)
    assert "loaded nightly from the ERP" in text and "read-only role" in text and "Data flow" in text
    assert {"Solution architecture", "Reporting layer"} & {c.title for c in architecture}

    links = by_type["link"]
    assert [c.title for c in links] == ["Data lineage portal", "Architecture decision records"]
    assert "Link: https://wiki.example.org/lineage" in links[0].text and "(lineage)" in links[0].text

    assert any("broken" in w and "skipped" in w for w in loaded.warnings)
    assert any("notes.bin skipped" in w for w in loaded.warnings)
    paths = [s["path"] for s in loaded.sources]
    assert "knowledge/lineage/orders_lineage.xlsx" in paths and not any("~$" in p for p in paths)
    assert set(file_hashes(folder, tmp_path)) >= set(paths)  # staleness checks see subfolders too


def test_doc_type_comes_from_the_folder_or_file_name():
    assert doc_type_of("lineage/orders") == "lineage"
    assert doc_type_of("specs/Source-to-Target Mapping v2") == "mapping"
    assert doc_type_of("Data Dictionary") == "dictionary"
    assert doc_type_of("metrics") == "metric" and doc_type_of("overview") == "overview"
    assert doc_type_of("meeting_notes") == "document"


def test_existing_knowledge_keeps_its_chunk_ids():
    ids = {c.id for c in load_knowledge(ROOT / "knowledge" / "private_banking", ROOT, 200, 50).chunks}
    assert {"overview:overview:0", "metric:metrics:0", "data_model:data_model:0"} <= ids


def test_a_lineage_question_is_answered_from_the_lineage_sheet(rag_env):  # noqa: F811
    project_docs(rag_env)
    config = load_config()
    entry = build(config, embedder=HashEmbedder())
    assert {"mapping", "lineage", "architecture", "link"} <= set(entry["doc_types"])
    evidence = Retriever(config, embedder=HashEmbedder()).search(
        "which job loads order_amount and where is it derived from", top_k=5)
    assert any(e.doc_type in ("lineage", "mapping") and "order_amount" in e.text for e in evidence)
