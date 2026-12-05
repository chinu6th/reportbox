"""Every chart type Agent C can choose: it is drawn, its plotted values pass the independent recomputation,
and a spec that does not fit the data or a wrong plotted value is caught."""
import copy

import pytest

from src.contracts import ChartDraft, ChartSpec, ReportSpec
from src.reporting import plot_data, render_charts
from src.reporting.charts import box_stats, squarify
from src.reporting.geo import locate
from src.reporting.verify import verify_report

REGIONS = ["EMEA", "APAC", "Americas"]
SEGMENTS = ["UHNW", "HNW", "Affluent"]
BY_REGION_SEGMENT = [
    {"region": r, "segment": s, "aum": 10.0 * (i + 1) + 3 * j, "revenue": 1.0 + i + 0.5 * j, "target": 12.0 * (i + 1)}
    for i, r in enumerate(REGIONS) for j, s in enumerate(SEGMENTS)
]
MONTHS = [{"month": f"2024-{m:02d}-28", "aum": 100.0 + 7 * m, "nna": [5, -3, 8, -6, 4, 2][m - 1],
           "clients": 40 + m} for m in range(1, 7)]
CLIENTS = [{"client_id": i, "segment": SEGMENTS[i % 3], "age": 30 + (i * 7) % 45,
            "aum": float((i * 37) % 90 + 5 + (400 if i == 7 else 0)), "revenue": float((i * 13) % 17 + 1)}
           for i in range(1, 25)]
PROJECT = [{"task": "Design", "phase": "Build", "start_date": "2024-01-08", "end_date": "2024-02-16"},
           {"task": "Data load", "phase": "Build", "start_date": "2024-02-01", "end_date": "2024-03-29"},
           {"task": "UAT", "phase": "Test", "start_date": "2024-04-01", "end_date": "2024-04-30"},
           {"task": "Go-live", "phase": "Run", "start_date": "2024-05-06", "end_date": "2024-05-10"}]
FUNNEL = [{"stage": "Leads", "prospects": 400}, {"stage": "Meetings", "prospects": 180},
          {"stage": "Proposals", "prospects": 75}, {"stage": "Onboarded", "prospects": 31}]
FLOWS = [{"from_product": "Cash", "to_product": "Funds", "amount": 40.0},
         {"from_product": "Cash", "to_product": "Bonds", "amount": 25.0},
         {"from_product": "Equities", "to_product": "Funds", "amount": 15.0},
         {"from_product": "Funds", "to_product": "Mandates", "amount": 30.0}]
BRIDGE = [{"driver": "Fees", "change": 12.0}, {"driver": "Interest", "change": 7.5},
          {"driver": "Costs", "change": -9.0}, {"driver": "FX", "change": -2.5}]
COUNTRIES = [{"country": "Switzerland", "aum": 120.0}, {"country": "Singapore", "aum": 80.0},
             {"country": "United States", "aum": 95.0}, {"country": "UAE", "aum": 40.0}]
BRANCHES = [{"branch": "Zurich", "lat": 47.37, "lon": 8.54, "aum": 50.0},
            {"branch": "Geneva", "lat": 46.2, "lon": 6.14, "aum": 35.0},
            {"branch": "London", "lat": 51.5, "lon": -0.12, "aum": 60.0}]


def chart(kind, **fields):
    return ChartSpec(type=kind, title=f"{kind} view", **fields)


CASES = {
    "bar": (chart("bar", x="region", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT),
    "hbar": (chart("hbar", x="region", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT),
    "grouped_bar": (chart("grouped_bar", x="region", y=["aum"], series="segment"), BY_REGION_SEGMENT),
    "stacked_bar": (chart("stacked_bar", x="region", y=["aum"], series="segment"), BY_REGION_SEGMENT),
    "stacked_bar_100": (chart("stacked_bar_100", x="region", y=["aum"], series="segment"), BY_REGION_SEGMENT),
    "bullet": (chart("bullet", x="region", y=["aum", "target"], aggregation="sum"), BY_REGION_SEGMENT),
    "combo": (chart("combo", x="month", y=["aum", "clients"]), MONTHS),
    "line": (chart("line", x="month", y=["aum"]), MONTHS),
    "area": (chart("area", x="month", y=["aum"]), MONTHS),
    "stacked_area": (chart("stacked_area", x="region", y=["aum"], series="segment"), BY_REGION_SEGMENT),
    "waterfall": (chart("waterfall", x="driver", y=["change"]), BRIDGE),
    "gantt": (chart("gantt", x="task", series="phase", start="start_date", end="end_date"), PROJECT),
    "pie": (chart("pie", x="region", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT),
    "donut": (chart("donut", x="segment", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT),
    "treemap": (chart("treemap", x="segment", y=["aum"], series="region"), BY_REGION_SEGMENT),
    "sunburst": (chart("sunburst", x="segment", y=["aum"], series="region"), BY_REGION_SEGMENT),
    "histogram": (chart("histogram", y=["aum"], bins=6), CLIENTS),
    "box": (chart("box", x="segment", y=["aum"]), CLIENTS),
    "scatter": (chart("scatter", x="age", y=["aum"], series="segment"), CLIENTS),
    "bubble": (chart("bubble", x="age", y=["aum", "revenue"]), CLIENTS),
    "heatmap": (chart("heatmap", x="segment", y=["revenue"], series="region"), BY_REGION_SEGMENT),
    "funnel": (chart("funnel", x="stage", y=["prospects"]), FUNNEL),
    "sankey": (chart("sankey", x="to_product", y=["amount"], series="from_product", aggregation="sum"), FLOWS),
    "map": (chart("map", x="country", y=["aum"]), COUNTRIES),
    "kpi": (chart("kpi", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT),
}


def verify(spec_chart, rows, plotted=None):
    spec = ReportSpec(title="t", summary="", chart=spec_chart, table_columns=[])
    plotted = plot_data(spec_chart, rows) if plotted is None else plotted
    return verify_report(spec, rows, list(rows[0]), plotted=plotted)


def failed(result):
    return {c.name for c in result.checks if not c.passed}


def test_every_chart_type_in_the_contract_has_a_case():
    kinds = set(ChartSpec.model_fields["type"].annotation.__args__) - {"table"}
    assert kinds == set(CASES)


@pytest.mark.parametrize("kind", sorted(CASES))
def test_each_chart_type_is_drawn_and_its_values_pass_verification(kind, tmp_path):
    spec_chart, rows = CASES[kind]
    paths, plotted = render_charts([spec_chart], rows, tmp_path, kind, dpi=40)
    assert paths[0] is not None and paths[0].stat().st_size > 1000, f"{kind} not drawn"
    result = verify(spec_chart, rows, plotted[0])
    assert not failed(result) & {"columns_exist", "chart_shape", "chart_values"}, result.issues


def test_the_map_also_takes_latitude_and_longitude_columns(tmp_path):
    spec_chart = chart("map", x="branch", y=["aum"], lat="lat", lon="lon")
    paths, plotted = render_charts([spec_chart], BRANCHES, tmp_path, "m", dpi=40)
    assert paths[0] is not None
    assert not failed(verify(spec_chart, BRANCHES, plotted[0])) & {"chart_shape", "chart_values"}


@pytest.mark.parametrize("kind,key", [("histogram", "aum"), ("box", "aum"), ("gantt", "end"), ("waterfall", "change"),
                                      ("sankey", "amount"), ("heatmap", "revenue")])
def test_a_wrong_plotted_value_is_caught_for_the_special_types(kind, key):
    spec_chart, rows = CASES[kind]
    drawn = copy.deepcopy(plot_data(spec_chart, rows))
    first = next(iter(drawn.values()))
    first[key][0] = (first[key][0] or 0) + 1
    assert "chart_values" in failed(verify(spec_chart, rows, drawn))


@pytest.mark.parametrize("spec_chart,rows,reason", [
    (chart("bullet", x="region", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT, "actual, then target"),
    (chart("bubble", x="age", y=["aum"]), CLIENTS, "bubble size"),
    (chart("scatter", x="segment", y=["aum"]), CLIENTS, "numeric x"),
    (chart("heatmap", x="segment", y=["aum"]), BY_REGION_SEGMENT, "needs a series"),
    (chart("sankey", x="to_product", y=["amount"]), FLOWS, "needs a series"),
    (chart("stacked_bar", x="region", y=["aum"], aggregation="sum"), BY_REGION_SEGMENT, "series column or several"),
    (chart("donut", x="driver", y=["change"]), BRIDGE, "negative"),
    (chart("treemap", x="driver", y=["change"]), BRIDGE, "negative"),
    (chart("histogram", y=["aum"], aggregation="sum"), CLIENTS, "aggregation must be 'none'"),
    (chart("gantt", x="task", start="start_date"), PROJECT, "start and end"),
    (chart("gantt", x="task", start="end_date", end="start_date"), PROJECT, "end is before start"),
    (chart("gantt", x="task", start="task", end="end_date"), PROJECT, "dates or numbers"),
    (chart("map", x="branch", y=["aum"]), BRANCHES, "not recognised"),
    (chart("map", x="branch", y=["aum"], lat="lat"), BRANCHES, "both lat and lon"),
    (chart("funnel", x="stage", y=["prospects"], series="stage"), FUNNEL, "takes no series"),
    (chart("pie", x="region", y=["aum"]), BY_REGION_SEGMENT, "x values repeat"),
])
def test_a_chart_that_does_not_fit_fails_its_shape_check(spec_chart, rows, reason):
    shape = next(c for c in verify(spec_chart, rows).checks if c.name == "chart_shape")
    assert not shape.passed and reason in shape.detail, shape.detail


def test_histogram_bins_hold_every_value_including_the_maximum():
    data = plot_data(chart("histogram", y=["aum"], bins=6), CLIENTS)[""]
    assert len(data["x"]) == 6 and sum(data["aum"]) == len(CLIENTS)


def test_box_statistics_follow_tukey_and_count_the_outlier():
    stats = box_stats([1, 2, 3, 4, 5, 6, 7, 8, 100])
    assert (stats["q1"], stats["median"], stats["q3"]) == (3, 5, 7)
    assert stats["high"] == 8 and stats["outliers"] == 1


def test_gantt_values_are_day_numbers_and_durations():
    data = plot_data(CASES["gantt"][0], PROJECT)
    assert data["Build"]["x"] == ["Design", "Data load"] and data["Build"]["duration_days"] == [39.0, 57.0]


def test_squarify_fills_the_box_with_areas_in_proportion():
    rects = squarify([6, 6, 4, 3, 2, 2, 1], 0, 0, 6, 4)
    assert abs(sum(w * h for _, _, w, h in rects) - 24) < 1e-9
    assert abs(rects[0][2] * rects[0][3] - 6) < 1e-9 and abs(rects[-1][2] * rects[-1][3] - 1) < 1e-9


def test_locations_resolve_by_name_code_alias_and_region():
    assert locate("Switzerland") == locate("CH") == locate("che") == (46.8, 8.2)
    assert locate("UAE") and locate("APAC") and locate("Latin America")
    assert locate("Atlantis") is None and locate(12) is None


def test_a_draft_maps_the_type_specific_fields():
    draft = ChartDraft(type="gantt", x="task", y=[], series="", aggregation="none", title="Plan",
                       start="start_date", end="end_date", bins=0)
    spec = draft.to_spec()
    assert (spec.start, spec.end, spec.bins, spec.lat) == ("start_date", "end_date", None, None)
    assert ChartDraft(type="histogram", x="", y=["aum"], series="", aggregation="none", title="",
                      bins=500).to_spec().bins == 50


def test_a_category_column_put_in_y_is_moved_to_series():
    # seen live: a heatmap of AUM by region and segment came back with y = ["segment"]
    from src.agents.visualizer import repair_chart
    from src.reporting.dataset import profile

    data = profile(BY_REGION_SEGMENT, list(BY_REGION_SEGMENT[0]))
    fixed = repair_chart(chart("heatmap", x="region", y=["segment"], aggregation="sum"), data)
    assert (fixed.x, fixed.series, fixed.y) == ("region", "segment", ["aum"])
    assert not failed(verify(fixed, BY_REGION_SEGMENT)) & {"columns_exist", "chart_shape", "chart_values"}
    pie = repair_chart(chart("pie", x="region", y=["segment"], aggregation="sum"), data)  # pie takes no series
    assert (pie.series, pie.y) == (None, ["aum"])
    good = chart("bar", x="region", y=["aum"], aggregation="sum")
    assert repair_chart(good, data) is good


def test_a_stacked_or_grouped_chart_with_nothing_to_split_becomes_a_plain_one():
    # seen live: an extra "stacked_bar" of one measure with no series failed verification twice
    from src.agents.visualizer import repair_chart
    from src.reporting.dataset import profile

    data = profile(BY_REGION_SEGMENT, list(BY_REGION_SEGMENT[0]))
    assert repair_chart(chart("stacked_bar", x="region", y=["aum"], aggregation="sum"), data).type == "bar"
    assert repair_chart(chart("stacked_area", x="region", y=["aum"], aggregation="sum"), data).type == "area"
    split = chart("stacked_bar", x="region", y=["aum"], series="segment")
    assert repair_chart(split, data) is split
