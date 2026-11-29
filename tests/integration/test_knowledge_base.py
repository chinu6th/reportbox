"""The knowledge base must stay true to the live database (drift detection).

Run with: pytest -m db
"""
import re

import pytest
import yaml

from src.config import ROOT
from src.contracts import sha256_text
from src.db.service import ReadQueryService

pytestmark = pytest.mark.db
KNOWLEDGE = ROOT / "knowledge" / "private_banking"


@pytest.fixture(scope="module")
def service():
    svc = ReadQueryService.from_config()
    svc.audit_enabled = False
    return svc


def _sample_queries():
    text = (KNOWLEDGE / "sample_queries.sql").read_text(encoding="utf-8")
    for block in re.split(r"\n(?=-- name:)", text)[1:]:
        name = re.search(r"-- name:\s*(\S+)", block).group(1)
        sql = "\n".join(line for line in block.splitlines() if not line.startswith("--")).strip().rstrip(";")
        yield name, sql


@pytest.mark.parametrize("name, sql", list(_sample_queries()))
def test_sample_queries_validate_and_return_rows(service, name, sql):
    validated = service.validate(sql)
    assert validated.passed, validated.messages
    result = service.execute(request_id=f"RB-KB-{name}", sql=sql, sql_hash=sha256_text(sql), approval_ref="kb-test")
    assert result.row_count > 0


def test_data_dictionary_matches_live_catalog(service):
    dictionary = yaml.safe_load((KNOWLEDGE / "data_dictionary.yaml").read_text(encoding="utf-8"))
    documented = {(t["name"], c["name"], c["type"]) for t in dictionary["tables"] for c in t["columns"]}
    live = {(f"{t.schema_name}.{t.name}", c.name, c.data_type) for t in service.catalog().tables for c in t.columns}
    assert documented == live, f"missing in dictionary: {live - documented}; not in database: {documented - live}"


def test_glossary_mappings_point_to_real_objects(service):
    glossary = yaml.safe_load((KNOWLEDGE / "glossary.yaml").read_text(encoding="utf-8"))
    catalog = service.catalog()
    columns = {f"{t.schema_name}.{t.name}.{c.name}" for t in catalog.tables for c in t.columns}
    tables = {f"{t.schema_name}.{t.name}" for t in catalog.tables}
    for term in glossary["terms"]:
        target = term.get("maps_to")
        if target:
            assert target in columns or target in tables, f"{term['term']} -> {target} does not exist"
        else:
            assert term.get("ambiguous"), f"{term['term']} maps to nothing but is not marked ambiguous"
