"""Several charts per report: Agent C may add extra views of the same rows; each one is drawn and verified."""
from src.agents.visualizer import select_extra_charts
from src.contracts import ChartDraft, ChartSpec, Insight, ReportSpec, VisualizerOutput
from src.reporting import plot_data, render_charts
from src.reporting.verify import verify_report

# a result with two category columns and two measures: several useful views
ROWS = [
    {"region": "Europe", "segment": "UHNW", "aum": 30.0, "revenue": 3.0},
    {"region": "Europe", "segment": "HNW", "aum": 20.0, "revenue": 1.0},
    {"region": "Asia", "segment": "UHNW", "aum": 25.0, "revenue": 2.0},
    {"region": "Asia", "segment": "HNW", "aum": 5.0, "revenue": 0.5},
]
COLUMNS = ["region", "segment", "aum", "revenue"]
MAIN = ChartSpec(type="bar", x="region", y=["aum"], aggregation="sum", title="AUM by region")
BY_SEGMENT = ChartSpec(type="pie", x="segment", y=["aum"], aggregation="sum", title="AUM share by segment")
SPLIT = ChartSpec(type="grouped_bar", x="region", y=["revenue"], series="segment", aggregation="none",
                  title="Revenue by region and segment")


def report(extra, summary="Europe holds the highest AUM at 50.", insights=()):
    return ReportSpec(title="AUM by region", summary=summary, insights=list(insights), chart=MAIN,
                      table_columns=COLUMNS, extra_charts=extra)


def check(spec, extra_plotted=None):
    plotted = plot_data(spec.chart, ROWS)
    if extra_plotted is None:
        extra_plotted = [plot_data(c, ROWS) for c in spec.extra_charts]
    return verify_report(spec, ROWS, COLUMNS, plotted=plotted, extra_plotted=extra_plotted)


def failed(result):
    return {c.name for c in result.checks if not c.passed}


def test_every_chart_is_checked_and_a_correct_report_passes():
    result = check(report([BY_SEGMENT, SPLIT]))
    assert result.passed, result.issues
    names = {c.name for c in result.checks}
    assert {"chart_values", "chart_values [chart 2]", "chart_values [chart 3]",
            "chart_shape [chart 2]", "columns_exist [chart 3]"} <= names


def test_an_extra_chart_with_wrong_plotted_values_fails_only_its_own_check():
    spec = report([BY_SEGMENT])
    wrong = plot_data(BY_SEGMENT, ROWS)
    wrong[""]["aum"][0] = 999.0
    assert failed(check(spec, extra_plotted=[wrong])) == {"chart_values [chart 2]"}


def test_an_extra_chart_on_a_missing_column_fails():
    bad = ChartSpec(type="bar", x="country", y=["aum"], aggregation="sum")
    assert {"columns_exist [chart 2]", "chart_values [chart 2]"} <= failed(check(report([bad]), extra_plotted=[{}]))


def test_an_extra_chart_that_is_not_drawn_fails_verification():
    assert "chart_values [chart 2]" in failed(check(report([BY_SEGMENT]), extra_plotted=[]))


def test_numbers_from_an_extra_chart_are_traceable_and_rankings_use_its_totals():
    # 55 is the UHNW total (30 + 25) that only the segment chart plots
    ok = report([BY_SEGMENT], insights=[Insight(text="UHNW is the largest segment with 55 in AUM.", claimed_values=[55])])
    assert check(ok).passed, check(ok).issues
    wrong = report([BY_SEGMENT], insights=[Insight(text="HNW is the largest segment.", claimed_values=[])])
    assert "ranking_claims" in failed(check(wrong))


def test_render_charts_draws_one_file_per_chart(tmp_path):
    paths, plotted = render_charts([MAIN, BY_SEGMENT, SPLIT], ROWS, tmp_path, "chart_v1", dpi=50)
    assert [p.name for p in paths] == ["chart_v1.png", "chart_v1_2.png", "chart_v1_3.png"]
    assert all(p.exists() for p in paths)
    assert plotted[1] == plot_data(BY_SEGMENT, ROWS)


def test_render_charts_skips_a_chart_that_does_not_fit_without_stopping_the_others(tmp_path):
    kpi_without_values = ChartSpec(type="kpi", y=["aum"], aggregation="none")
    paths, plotted = render_charts([MAIN, kpi_without_values, BY_SEGMENT], [], tmp_path, "c", dpi=50)
    assert paths == [None, None, None]  # nothing to draw for an empty result, and no exception
    paths, _ = render_charts([MAIN, ChartSpec(type="bar", x="nope", y=["aum"]), BY_SEGMENT], ROWS, tmp_path, "d", dpi=50)
    assert paths[0] is not None and paths[2] is not None


def test_select_extra_charts_drops_tables_repeats_and_keeps_the_limit():
    table = ChartSpec(type="table")
    spec = report([MAIN, table, BY_SEGMENT, BY_SEGMENT, SPLIT])
    assert select_extra_charts(spec, 3).extra_charts == [BY_SEGMENT, SPLIT]
    assert select_extra_charts(spec, 1).extra_charts == [BY_SEGMENT]
    assert select_extra_charts(spec, 0).extra_charts == []


def test_visualizer_output_maps_additional_charts_and_defaults_to_none():
    draft = ChartDraft(type="pie", x="segment", y=["aum"], series="", aggregation="sum", title="Share")
    base = {"title": "t", "summary": "s", "insights": [],
            "chart": {"type": "bar", "x": "region", "y": ["aum"], "series": "", "aggregation": "sum", "title": ""},
            "table_columns": []}
    assert VisualizerOutput.model_validate(base).to_spec().extra_charts == []
    spec = VisualizerOutput.model_validate({**base, "additional_charts": [draft.model_dump()]}).to_spec()
    assert spec.extra_charts == [ChartSpec(type="pie", x="segment", y=["aum"], aggregation="sum", title="Share")]
    assert spec.charts[0].x == "region" and len(spec.charts) == 2
