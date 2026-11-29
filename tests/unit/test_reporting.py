"""Phase 5: deterministic charts, verification (Agent D), PDF and the delivery gate."""
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.contracts import (
    Approval,
    ChartSpec,
    Insight,
    ReportSpec,
    Requirement,
    SortSpec,
    VerificationResult,
    sha256_text,
)
from src.observability import ReportBoxError
from src.reporting import ReportPackage, check_delivery_gate, deliver, extract_numbers, mask_rows, plot_data, render_chart
from src.reporting.exports import unique_path
from src.reporting.verify import verify_report

# Scenario-1-like result: top customers by AUM at 2024-12-31
ROWS = [
    {"customer_id": 1012, "segment": "UHNW", "total_aum": 25312447.12},
    {"customer_id": 1003, "segment": "UHNW", "total_aum": 18950000.00},
    {"customer_id": 1021, "segment": "HNW", "total_aum": 12400310.55},
    {"customer_id": 1007, "segment": "HNW", "total_aum": 10250000.00},
]
COLUMNS = ["customer_id", "segment", "total_aum"]
TOTAL = sum(r["total_aum"] for r in ROWS)  # 66,912,757.67
REQ = Requirement(request_id="r", app_id="a", title="Top customers by AUM", intent="Top 10 customers by AUM above 10 million",
                  limit=10, sort=[SortSpec(by="AUM", direction="desc")])
CONTEXT = "Top 10 customers by AUM at the end of 2024 with AUM above 10 million"
CHART = ChartSpec(type="bar", x="customer_id", y=["total_aum"], aggregation="none", title="AUM by customer")


def spec(summary="Customer 1012 holds the highest AUM at 25.31 million.", insights=None, chart=CHART, **kw):
    insights = insights if insights is not None else [
        Insight(text="The four customers above 10 million hold 66.91 million in total.", claimed_values=[TOTAL]),
        Insight(text="Customer 1007 is the smallest of the group with 10,250,000.", claimed_values=[10250000]),
        Insight(text="Customer 1012 alone accounts for 37.8% of the total.", claimed_values=[37.8]),
    ]
    return ReportSpec(title=kw.get("title", "Top customers by AUM, end of 2024"), summary=summary,
                      insights=insights, chart=chart, table_columns=kw.get("table_columns", COLUMNS))


def run(report, rows=ROWS, columns=COLUMNS, plotted=None, truncated=False, requirement=REQ):
    plotted = plot_data(report.chart, rows) if plotted is None and report.chart.y and all(
        c in columns for c in [report.chart.x, *report.chart.y] if c) else (plotted or {})
    return verify_report(report, rows, columns, truncated=truncated, plotted=plotted, requirement=requirement,
                         context_text=CONTEXT, tolerance=0.005)


def failed(result: VerificationResult) -> set[str]:
    return {c.name for c in result.checks if not c.passed}


# --------------------------------------------------------------------------- number parsing
@pytest.mark.parametrize("text, value, percent", [
    ("25.31 million", 25.31e6, False), ("CHF 25,312,447.12", 25312447.12, False), ("4.5%", 4.5, True),
    ("450k", 450e3, False), ("1.2bn", 1.2e9, False), ("12 per cent", 12, True), ("-3.2M", -3.2e6, False),
])
def test_extract_numbers(text, value, percent):
    (number,) = extract_numbers(text)
    assert number.value == pytest.approx(value) and number.percent is percent


def test_dates_quarters_and_identifiers_are_not_numbers():
    assert [n.value for n in extract_numbers("On 2024-12-31 (Q4), candidate m1-d2 ranked")] == []


# --------------------------------------------------------------------------- verifier: correct report passes
def test_correct_report_passes_every_check():
    result = run(spec())
    assert result.passed, result.issues
    assert {c.name for c in result.checks} >= {
        "dataset_complete", "empty_result", "columns_exist", "chart_shape", "chart_values", "row_limit", "ordering",
        "numbers_traceable", "claimed_values", "ranking_claims", "entity_values"}


def test_line_chart_with_month_names_and_growth_passes():
    rows = [{"month_end": "2024-01-31", "revenue": 100000.0}, {"month_end": "2024-02-29", "revenue": 125000.0},
            {"month_end": "2024-03-31", "revenue": 90000.0}]
    report = ReportSpec(
        title="Monthly revenue 2024", summary="Revenue peaked in February 2024 at 125,000 and was lowest in March 2024.",
        insights=[Insight(text="Revenue grew 25% from January to February.", claimed_values=[25]),
                  Insight(text="Total revenue for the period was 315 thousand.", claimed_values=[315000])],
        chart=ChartSpec(type="line", x="month_end", y=["revenue"]), table_columns=["month_end", "revenue"])
    req = Requirement(request_id="r", app_id="a", title="Monthly revenue trend", intent="Monthly revenue trend for 2024",
                      sort=[SortSpec(by="month", direction="asc")])
    result = verify_report(report, rows, ["month_end", "revenue"], plotted=plot_data(report.chart, rows),
                           requirement=req, context_text="Monthly revenue trend for 2024")
    assert result.passed, result.issues


# --------------------------------------------------------------------------- verifier: injected mismatches (exit gate)
def test_wrong_total_is_caught():
    bad = spec(insights=[Insight(text="Together they hold 73.6 million.", claimed_values=[73.6e6])])
    result = run(bad)
    assert {"numbers_traceable", "claimed_values"} <= failed(result)
    assert "73.6 million" in " ".join(result.issues)


def test_wrong_top_one_is_caught():
    result = run(spec(summary="Customer 1003 holds the highest AUM."))
    assert failed(result) == {"ranking_claims"}
    assert "1012" in " ".join(result.issues)


def test_second_highest_is_not_mistaken_for_a_top_claim():
    assert run(spec(summary="Customer 1003 has the second highest AUM.")).passed


def test_missing_column_is_caught():
    chart = ChartSpec(type="bar", x="customer_id", y=["aum_total"])
    result = run(spec(chart=chart), plotted={})
    assert {"columns_exist", "chart_values"} <= failed(result)


def test_fabricated_number_is_caught():
    bad = spec(insights=[Insight(text="Average account tenure is 7.4 years.", claimed_values=[7.4])])
    assert {"numbers_traceable", "claimed_values"} <= failed(run(bad))


def test_value_attributed_to_the_wrong_entity_is_caught():
    result = run(spec(summary="Customer 1021 holds 18.95 million."))
    assert failed(result) == {"entity_values"}


def test_plotted_values_that_differ_from_the_data_are_caught():
    plotted = plot_data(CHART, ROWS)
    plotted[""]["total_aum"][0] = 99.0
    assert "chart_values" in failed(run(spec(), plotted=plotted))


def test_insights_from_an_empty_result_are_caught():
    result = run(spec(summary="No customer matched."), rows=[], plotted={})
    assert "empty_result" in failed(result)
    assert run(spec(summary="No customer matched.", insights=[]), rows=[], plotted={}).passed


def test_truncated_result_row_limit_and_ordering():
    assert "dataset_complete" in failed(run(spec(), truncated=True))
    req = REQ.model_copy(update={"limit": 3})
    assert "row_limit" in failed(run(spec(), requirement=req))
    shuffled = [ROWS[1], ROWS[0], ROWS[2], ROWS[3]]
    assert "ordering" in failed(run(spec(), rows=shuffled))


def test_repeated_x_needs_an_aggregation():
    by_segment = ChartSpec(type="bar", x="segment", y=["total_aum"], aggregation="none")
    report = spec(summary="UHNW leads.", insights=[], chart=by_segment)
    assert "chart_shape" in failed(run(report))
    summed = by_segment.model_copy(update={"aggregation": "sum"})
    report = spec(summary="UHNW holds the highest AUM at 44.26 million.", insights=[], chart=summed)
    result = run(report)
    assert result.passed, result.issues
    assert plot_data(summed, ROWS)[""]["total_aum"] == pytest.approx([44262447.12, 22650310.55])


def test_kpi_and_pie_shape_rules():
    kpi = spec(summary="Total AUM is 66.91 million.", insights=[], chart=ChartSpec(type="kpi", y=["total_aum"]))
    assert "chart_shape" in failed(run(kpi))
    kpi_sum = spec(summary="Total AUM is 66.91 million.", insights=[],
                   chart=ChartSpec(type="kpi", y=["total_aum"], aggregation="sum"))
    assert run(kpi_sum).passed
    negative = [dict(r, total_aum=-r["total_aum"]) for r in ROWS]
    pie = spec(summary="Shares by customer.", insights=[], chart=ChartSpec(type="pie", x="customer_id", y=["total_aum"]))
    assert "chart_shape" in failed(run(pie, rows=negative))


# --------------------------------------------------------------------------- charts
@pytest.mark.parametrize("chart", [
    CHART,
    ChartSpec(type="line", x="customer_id", y=["total_aum"]),
    ChartSpec(type="pie", x="segment", y=["total_aum"], aggregation="sum"),
    ChartSpec(type="grouped_bar", x="segment", y=["total_aum"], series="customer_id", aggregation="sum"),
    ChartSpec(type="kpi", y=["total_aum"], aggregation="sum", title="Total AUM"),
])
def test_render_chart_writes_png_and_returns_plotted_values(tmp_path, chart):
    path, plotted = render_chart(chart, ROWS, tmp_path / "c.png", dpi=60)
    assert path.exists() and path.read_bytes()[:4] == b"\x89PNG"
    assert plotted == plot_data(chart, ROWS)


def test_table_chart_draws_nothing(tmp_path):
    assert render_chart(ChartSpec(type="table"), ROWS, tmp_path / "t.png") == (None, {})


# --------------------------------------------------------------------------- masking, files
def test_mask_rows_modes():
    rows = [{"name": "Alice", "n": 3}, {"name": "Bob", "n": 4}]
    pseudo = mask_rows(rows, ["name", "n"], "pseudonym")
    assert pseudo[0]["name"].startswith("masked-") and pseudo[0]["name"] != pseudo[1]["name"] and pseudo[0]["n"] == 3
    assert mask_rows(rows, ["name"], "pseudonym")[0]["name"] == pseudo[0]["name"]  # stable
    assert mask_rows(rows, ["name"], "redact")[0]["name"] == "[masked]"
    assert mask_rows(rows, ["name"], "none") == rows


def test_unique_path(tmp_path):
    first = unique_path(tmp_path, "r", "pdf")
    first.write_text("x")
    assert unique_path(tmp_path, "r", "pdf").name == "r-2.pdf"


# --------------------------------------------------------------------------- delivery gate + PDF
SQL = "SELECT customer_id, segment, total_aum FROM t"


def package(tmp_path, *, verified=True, sql_approved=True, report_approved=True, approve_hash=None):
    report = spec()
    verification = run(report) if verified else VerificationResult(passed=False, issues=["x: broken"])
    pkg = ReportPackage(app_id="pb", app_name="Private Banking", request_id="RB-T-1", request_text=CONTEXT,
                        spec=report, columns=COLUMNS, rows=ROWS, sql=SQL, sql_hash=sha256_text(SQL),
                        verification=verification, approvals=[],
                        run_meta={"environment": "dev", "adapter": "postgresql", "index_version": "v1",
                                  "prompt_versions": {"visualizer.spec": "1.0.0"}, "llm_profiles": {"visualizer": "p:m"}},
                        chart_path=render_chart(report.chart, ROWS, tmp_path / "c.png", dpi=60)[0],
                        policy_version="pb-policy-3", generated_at=datetime(2026, 11, 29, tzinfo=timezone.utc))
    if sql_approved:
        pkg.approvals.append(Approval(kind="sql", actor="alice", decision="approve", artifact_hash=pkg.sql_hash))
    if report_approved:
        pkg.approvals.append(Approval(kind="report", actor="bob", decision="approve",
                                      artifact_hash=approve_hash or pkg.report_hash))
    return pkg


def test_delivery_writes_pdf_csv_xlsx_with_unique_names(tmp_path):
    pkg = package(tmp_path)
    files = deliver(pkg, tmp_path / "out", formats=["pdf", "csv", "xlsx"])
    again = deliver(pkg, tmp_path / "out", formats=["pdf"])
    assert [f["format"] for f in files] == ["pdf", "csv", "xlsx"]
    assert files[0]["path"] != again[0]["path"]
    pdf = Path(files[0]["path"]).read_bytes()
    assert pdf.startswith(b"%PDF") and len(pdf) > 5000
    assert Path(files[1]["path"]).read_text(encoding="utf-8").splitlines()[0] == "customer_id,segment,total_aum"
    assert all(len(f["sha256"]) == 64 for f in files)


@pytest.mark.parametrize("kwargs, code", [
    ({"verified": False}, "RB-VERIFY-002"),
    ({"sql_approved": False}, "RB-APPROVAL-001"),
    ({"report_approved": False}, "RB-APPROVAL-003"),
    ({"approve_hash": "0" * 64}, "RB-APPROVAL-003"),
])
def test_delivery_gate_blocks(tmp_path, kwargs, code):
    pkg = package(tmp_path, **kwargs)
    with pytest.raises(ReportBoxError) as error:
        deliver(pkg, tmp_path / "out", formats=["pdf"])
    assert error.value.code == code
    assert not (tmp_path / "out").exists()


def test_changed_sql_after_approval_blocks_delivery(tmp_path):
    pkg = package(tmp_path)
    pkg.sql = SQL + " WHERE 1 = 1"
    pkg.sql_hash = sha256_text(pkg.sql)
    with pytest.raises(ReportBoxError) as error:
        check_delivery_gate(pkg)
    assert error.value.code == "RB-APPROVAL-002"


def test_pdf_text_contains_provenance(tmp_path):
    from pypdf import PdfReader

    files = deliver(package(tmp_path), tmp_path / "out", formats=["pdf"])
    text = " ".join(page.extract_text() for page in PdfReader(files[0]["path"]).pages)
    for expected in ("Top customers by AUM", "Key insights", "Verification", "Appendix A - SQL", "Provenance",
                     "RB-T-1", sha256_text(SQL)[:12], "pb-policy-3", "visualizer.spec 1.0.0", "alice", "bob"):
        assert expected in text, expected


def test_table_cells_keep_years_and_ids_plain():
    from src.reporting.dataset import fmt_cell

    assert fmt_cell("year", 2024) == "2024" and fmt_cell("customer_id", 1012) == "1012"
    assert fmt_cell("report_month", 12) == "12" and fmt_cell("total_aum", 25312447.12) == "25,312,447.12"


def test_wrong_category_count_is_caught():
    # ROWS: 2 UHNW and 2 HNW customers
    assert run(spec(summary="Two of the customers are UHNW; 2 are HNW.")).passed
    bad = run(spec(summary="3 of the customers are UHNW and 1 is HNW."))
    assert "numbers_traceable" in failed(bad) and "'3'" in " ".join(bad.issues)


def test_facts_name_the_row_entity_and_category_counts():
    from src.reporting.dataset import profile

    facts = profile(ROWS, COLUMNS).facts_text()
    assert "max=25,312,447.12 (25.31 million) at customer_id=1012" in facts
    assert "rows per value: UHNW=2, HNW=2" in facts


def test_number_words_are_checked():
    assert run(spec(summary="Two of the customers are UHNW.")).passed
    bad = run(spec(summary="Three of the four customers are UHNW."))
    assert "numbers_traceable" in failed(bad) and "'Three'" in " ".join(bad.issues)


@pytest.mark.parametrize("rows, columns, requested, expected", [
    (ROWS, COLUMNS, None, ("bar", "customer_id", ["total_aum"])),
    (ROWS, COLUMNS, "table", ("table", None, ["total_aum"])),
    ([{"year": 2024, "month": m, "revenue": 10.0 * m} for m in (1, 2, 3)], ["year", "month", "revenue"], None,
     ("line", "month", ["revenue"])),
    (ROWS[:1], COLUMNS, None, ("table", None, ["total_aum"])),
])
def test_table_is_replaced_by_a_chart_unless_requested(rows, columns, requested, expected):
    from src.agents.visualizer import default_chart
    from src.reporting.dataset import profile

    table = spec(chart=ChartSpec(type="table", y=["total_aum"]))
    if "revenue" in columns:
        table = spec(chart=ChartSpec(type="table", y=["revenue"]))
    chart = default_chart(table, rows, profile(rows, columns), requested).chart
    assert (chart.type, chart.x, chart.y) == expected


def test_dates_in_the_request_allow_their_year():
    report = spec(summary="Customers above 10 million at the end of 2024.", insights=[])
    rows = ROWS
    assert "numbers_traceable" in failed(verify_report(report, rows, COLUMNS, plotted=plot_data(CHART, rows),
                                                       requirement=REQ, context_text="as of last month"))
    assert verify_report(report, rows, COLUMNS, plotted=plot_data(CHART, rows), requirement=REQ,
                         context_text="Top customers at 2024-12-31 above 10 million").passed


def test_superlatives_about_negative_values_rank_by_size():
    rows = [{"customer_id": 1011, "total_nna": -1196376.19}, {"customer_id": 1043, "total_nna": -563.87},
            {"customer_id": 1013, "total_nna": -649969.40}]
    chart = ChartSpec(type="bar", x="customer_id", y=["total_nna"])
    columns = ["customer_id", "total_nna"]

    def check(summary):
        report = ReportSpec(title="Negative NNA in 2024", summary=summary, chart=chart, table_columns=columns)
        return verify_report(report, rows, columns, plotted=plot_data(chart, rows), context_text="2024")

    assert check("Customer 1011 had the highest negative net new assets at -1,196,376.19.").passed
    assert check("Customer 1011 had the largest outflow.").passed
    assert check("Customer 1043 had the smallest outflow at -563.87.").passed
    assert not check("Customer 1043 had the largest outflow.").passed       # wrong by size
    assert not check("Customer 1013 had the highest negative NNA.").passed  # neither extreme


def test_pseudonyms_are_not_numbers_and_subtotals_are_known():
    assert extract_numbers("Client masked-63e81b leads; [masked] follows. Masked-003147 is next.") == []
    rows = [{"product_type": "Bond", "risk_level": "Low", "nna": 100.0}, {"product_type": "Bond", "risk_level": "High", "nna": 50.0},
            {"product_type": "Fund", "risk_level": "Low", "nna": 30.0}]
    columns = ["product_type", "risk_level", "nna"]
    chart = ChartSpec(type="table", y=["nna"])
    from src.reporting.dataset import profile

    assert "subtotal of nna per product_type: Bond=150" in profile(rows, columns).facts_text()

    def check(summary):
        report = ReportSpec(title="NNA", summary=summary, chart=chart, table_columns=columns)
        return verify_report(report, rows, columns, plotted={}, context_text="")

    assert check("Bonds brought 150 in net new assets across risk levels.").passed
    assert check("Fund had the lowest net new assets.").passed      # by product-type subtotal (30 vs 150)
    assert check("Bond had the highest net new assets.").passed     # by subtotal and by single row
    assert not check("Fund had the highest net new assets.").passed
    assert not check("Bonds brought 160 in net new assets across risk levels.").passed
