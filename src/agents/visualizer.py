"""Agent C - visualizer: chart choice and narrative for an executed, approved query.

The LLM sees computed facts (sums, averages, extremes with their entity) plus a
sample of rows, so it can quote real numbers. Its output is a ``ReportSpec``: one
main chart that answers the request and, when the data has several dimensions or
measures, extra charts with other views of it. Agent D then checks every number
and every plotted value of every chart deterministically.
"""
from __future__ import annotations

from typing import Any

from ..contracts import ChartSpec, ReportSpec, Requirement, VisualizerOutput
from ..llm import get_llm
from ..observability import Event, log_event
from ..reporting.dataset import DatasetProfile, is_calendar_part, label_key, profile
from ..reporting.verify import SERIES_FORBIDDEN, SPLIT, Y_COUNT

MAX_CHART_CATEGORIES = 30


def default_chart(spec: ReportSpec, rows: list[dict], data: DatasetProfile, requested: str | None) -> ReportSpec:
    """A table is kept only when the requester asked for one or no chart fits; otherwise the
    rows get a bar chart (a line for time). Deterministic, so the choice does not depend on the model."""
    if spec.chart.type != "table" or requested == "table" or not 2 <= len(rows) <= MAX_CHART_CATEGORIES:
        return spec
    numeric = data.numeric_columns()
    y = [c for c in spec.chart.y if c in numeric][:2] or numeric[:1]
    unique = [c for c in data.columns if len({label_key(r.get(c)) for r in rows}) == len(rows)]
    candidates = [data.label_column] + [c for c in data.columns if is_calendar_part(c) or data.stats[c].kind == "date"]
    x = next((c for c in candidates if c and c in unique and c not in y), None)
    if not y or x is None:
        return spec
    kind = "line" if data.stats[x].kind == "date" or is_calendar_part(x) else "bar"
    chart = spec.chart.model_copy(update={"type": kind, "x": x, "y": y, "series": None, "aggregation": "none",
                                          "title": spec.chart.title or spec.title})
    log_event(Event.VISUALIZER_COMPLETED, f"table replaced by a {kind} chart", outcome="warn", x=x, y=y)
    return spec.model_copy(update={"chart": chart})


def repair_chart(chart: ChartSpec, data: DatasetProfile) -> ChartSpec:
    """Fix the common field mix-up deterministically: a category column put in y (e.g. a heatmap's second
    axis) moves to series when the type takes one, and y gets a numeric measure. Anything else is left to
    the verifier and the model's retry."""
    if chart.type in ("table", "gantt") or not data.row_count:
        return chart
    if chart.type in SPLIT and not chart.series and len(chart.y) < 2:  # nothing to stack or group: a plain view
        plain = "area" if chart.type == "stacked_area" else "bar"
        log_event(Event.VISUALIZER_COMPLETED, f"{chart.type} without a split drawn as {plain}", outcome="warn")
        chart = chart.model_copy(update={"type": plain})
    kinds = data.kinds()
    categories = [y for y in chart.y if kinds.get(y) in ("text", "date")]
    if not categories:
        return chart
    y = [c for c in chart.y if c not in categories]
    series = chart.series
    if not series and chart.type not in SERIES_FORBIDDEN and categories[0] != chart.x:
        series = categories[0]
    if len(y) < Y_COUNT.get(chart.type, (1, 8))[0]:
        used = {chart.x, series, *y}
        y += [c for c in data.numeric_columns() if c not in used][:Y_COUNT.get(chart.type, (1, 8))[0] - len(y)]
    repaired = chart.model_copy(update={"y": y, "series": series})
    log_event(Event.VISUALIZER_COMPLETED, f"{chart.type} fields repaired: category column(s) {categories} out of y",
              outcome="warn", y=y, series=series)
    return repaired


def repair_charts(spec: ReportSpec, data: DatasetProfile) -> ReportSpec:
    return spec.model_copy(update={"chart": repair_chart(spec.chart, data),
                                   "extra_charts": [repair_chart(c, data) for c in spec.extra_charts]})


def _view_key(chart: ChartSpec) -> tuple:
    return (chart.type, chart.x or "", tuple(chart.y), chart.series or "", chart.aggregation,
            chart.start or "", chart.end or "", chart.lat or "", chart.lon or "", chart.bins or 0)


def select_extra_charts(spec: ReportSpec, limit: int) -> ReportSpec:
    """Keep at most ``limit`` extra charts: no tables (the data table is always in the report) and no
    chart that repeats the main one or an earlier extra. Deterministic."""
    seen = {_view_key(spec.chart)}
    kept: list[ChartSpec] = []
    for chart in spec.extra_charts:
        key = _view_key(chart)
        if chart.type == "table" or not chart.y or key in seen or len(kept) >= limit:
            continue
        seen.add(key)
        kept.append(chart)
    if len(kept) != len(spec.extra_charts):
        log_event(Event.VISUALIZER_COMPLETED, f"extra charts: kept {len(kept)} of {len(spec.extra_charts)}",
                  outcome="warn", limit=limit)
    return spec.model_copy(update={"extra_charts": kept})


def visualize(requirement: Requirement, result: dict, *, app_name: str, feedback: str = "",
              sample_rows: int = 50, max_insights: int = 5, max_charts: int = 4, llm: Any = None) -> ReportSpec:
    llm = llm or get_llm("visualizer")
    rows, columns = result["rows"], result["columns"]
    data = profile(rows, columns, truncated=result.get("truncated", False))
    out: VisualizerOutput = llm.structured_prompt(
        "visualizer.spec", VisualizerOutput, app_name=app_name, requirement=requirement,
        columns="\n".join(f"{c}: {k}" for c, k in data.kinds().items()) or "(no columns)",
        facts=data.facts_text(), rows=rows[:sample_rows], row_count=len(rows),
        preferred_chart=requirement.output or "(none)", max_insights=max_insights,
        max_extra_charts=max(0, max_charts - 1), feedback=feedback or "(none)",
    )
    spec = repair_charts(out.to_spec(), data)
    spec = select_extra_charts(default_chart(spec, rows, data, requirement.output), max(0, max_charts - 1))
    if len(spec.insights) > max_insights:
        spec = spec.model_copy(update={"insights": spec.insights[:max_insights]})
    log_event(Event.VISUALIZER_COMPLETED, spec.title[:120], chart=spec.chart.type, x=spec.chart.x, y=spec.chart.y,
              aggregation=spec.chart.aggregation, extra_charts=[f"{c.type}:{c.x}/{','.join(c.y)}" for c in spec.extra_charts],
              insights=len(spec.insights), rows=len(rows), retry=bool(feedback))
    return spec
