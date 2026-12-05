"""A business requirement document (BRD) is read as one report specification: it reaches the studio
upload, is searched part by part, and ordinary BRD prose is not mistaken for a data change or a chart choice."""
import pytest
from streamlit.testing.v1 import AppTest

from src.agents.interpreter import WRITE_PATTERN, document_queries, requested_output, search_document
from src.contracts import Evidence
from tests.unit.test_studio_app import APP, studio  # noqa: F401  (fixture)
from tests.unit.test_workflow import env  # noqa: F401  (fixture)

BRD = """# Business Requirement Document: Client AUM Overview

## 1. Background
The CIO office reviews client assets every quarter. Grant access to the RM team and the CIO office.
Users must not delete from the extract. Please update this set of reports monthly.

## 2. Objective
Show total AUM by client segment and region at the latest month-end, for each line of business.

## 3. Filters
Exclude closed accounts. Only clients with AUM above 1 million.

## 4. Layout
""" + "\n".join(f"Note {i}: details of the report layout and its review steps." for i in range(80))


@pytest.mark.parametrize("prose", [
    "Grant access to the RM team and the CIO office.", "Users must not delete from the extract.",
    "Please update this set of reports monthly.", "Revoke access when an RM leaves the bank.",
])
def test_brd_prose_is_not_a_write_request(prose):
    assert not WRITE_PATTERN.search(prose)


@pytest.mark.parametrize("sql", [
    "GRANT ALL PRIVILEGES ON public.dim_customer TO bob", "revoke insert on dim_customer from public",
    'delete from "public"."fact_portfolio"', "update dim_account set status='x'",
])
def test_sql_write_shapes_are_still_caught(sql):
    assert WRITE_PATTERN.search(sql)


def test_chart_words_in_a_document_do_not_set_the_output():
    assert requested_output("for each line of business", None, document=True) is None
    assert requested_output("for each line of business", None) == "line"      # a short prompt keeps the old rule
    assert requested_output("Layout: a bar chart by segment", "bar", document=True) == "bar"


def test_a_long_document_is_searched_part_by_part():
    parts = document_queries(BRD)
    assert 1 < len(parts) <= 8 and all(len(p) <= 1500 for p in parts)
    assert "Objective" in parts[0]

    class Retriever:
        def __init__(self):
            self.queries = []

        def search(self, query, top_k=None):
            self.queries.append(query)
            n = len(self.queries)
            return [Evidence(source_id="metric:aum", doc_type="metric", text="AUM", index_version="v", score=0.5 + n / 100),
                    Evidence(source_id=f"column:{n}", doc_type="column", text="c", index_version="v", score=0.4),
                    Evidence(source_id="sample:1", doc_type="sample_query", text="SELECT", index_version="v", score=0.99)]

    retriever = Retriever()
    found = search_document(retriever, BRD, top_k=3, exclude=("sample_query",))
    assert len(retriever.queries) == len(parts)
    assert found[0].source_id == "metric:aum" and found[0].score == pytest.approx(0.5 + len(parts) / 100)
    assert len(found) == 3 and "sample:1" not in [e.source_id for e in found]


def test_a_brd_goes_through_the_workflow_as_a_document(env):  # noqa: F811
    workflow, model, adapter = env()
    status = workflow.start(BRD, title="client_aum_overview", source="document")
    assert status.stage == "awaiting_sql_approval", status.state.get("message")  # not refused for "grant access"
    assert len(workflow.retriever.queries) > 1                                     # searched part by part
    assert status.state["requirement"]["source"] == "document"


def test_the_studio_offers_the_brd_upload(studio):  # noqa: F811
    at = studio[0]
    at.run()
    assert not at.exception, at.exception
    at.segmented_control(key="source").set_value("BRD document").run()
    assert not at.exception, at.exception  # the uploader used to fail on a fractional size limit
    assert any("Accepted:" in c.value and "10 MB" in c.value for c in at.caption)
