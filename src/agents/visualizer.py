"""Agent C - visualizer: chart choice and narrative for an executed, approved query.

The LLM sees computed facts (sums, averages, extremes with their entity) plus a
sample of rows, so it can quote real numbers. Its output is a ``ReportSpec``;
Agent D then checks every number and plotted value deterministically.
"""
from __future__ import annotations

from typing import Any

from ..contracts import ReportSpec, Requirement, VisualizerOutput
from ..llm import get_llm
from ..observability import Event, log_event
from ..reporting.dataset import DatasetProfile, is_calendar_part, label_key, profile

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


def visualize(requirement: Requirement, result: dict, *, app_name: str, feedback: str = "",
              sample_rows: int = 50, max_insights: int = 5, llm: Any = None) -> ReportSpec:
    llm = llm or get_llm("visualizer")
    rows, columns = result["rows"], result["columns"]
    data = profile(rows, columns, truncated=result.get("truncated", False))
    out: VisualizerOutput = llm.structured_prompt(
        "visualizer.spec", VisualizerOutput, app_name=app_name, requirement=requirement,
        columns="\n".join(f"{c}: {k}" for c, k in data.kinds().items()) or "(no columns)",
        facts=data.facts_text(), rows=rows[:sample_rows], row_count=len(rows),
        preferred_chart=requirement.output or "(none)", max_insights=max_insights, feedback=feedback or "(none)",
    )
    spec = default_chart(out.to_spec(), rows, data, requirement.output)
    if len(spec.insights) > max_insights:
        spec = spec.model_copy(update={"insights": spec.insights[:max_insights]})
    log_event(Event.VISUALIZER_COMPLETED, spec.title[:120], chart=spec.chart.type, x=spec.chart.x, y=spec.chart.y,
              aggregation=spec.chart.aggregation, insights=len(spec.insights), rows=len(rows), retry=bool(feedback))
    return spec
