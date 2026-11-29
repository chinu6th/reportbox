"""Deterministic charts from a ChartSpec and result rows (matplotlib, no LLM).

``plot_data`` computes exactly the numbers that get drawn; ``render_chart`` draws
them and returns the same data, so Agent D can compare what is plotted against
its own recomputation from the rows.
"""
from __future__ import annotations

from pathlib import Path

from ..contracts import ChartSpec
from .dataset import fmt_number, is_number, label_key

PALETTE = ["#2a6fdb", "#e07a1f", "#2e9e6a", "#c23b5a", "#7a5cc7", "#8a8f98", "#d4a417", "#1f9fb5"]
NO_SERIES = ""


def plot_data(spec: ChartSpec, rows: list[dict]) -> dict[str, dict[str, list]]:
    """{series_label: {"x": [...], "<y column>": [...]}} in first-appearance order.

    aggregation "none" plots rows as they are; otherwise rows are grouped by x (and series).
    """
    if spec.type == "table":
        return {}
    y_columns = list(spec.y)
    groups: dict[str, dict[str, dict[str, list[float]]]] = {}
    for row in rows:
        series = label_key(row.get(spec.series)) if spec.series else NO_SERIES
        x = label_key(row.get(spec.x)) if spec.x else NO_SERIES
        bucket = groups.setdefault(series, {})
        if spec.aggregation == "none":
            x = f"{x}\x00{sum(len(v) for v in bucket.values())}"  # keep every row, even repeated x values
        cell = bucket.setdefault(x, {y: [] for y in y_columns})
        for y in y_columns:
            value = row.get(y)
            if is_number(value):
                cell[y].append(float(value))
    out: dict[str, dict[str, list]] = {}
    for series, bucket in groups.items():
        data: dict[str, list] = {"x": [x.split("\x00")[0] for x in bucket]}
        for y in y_columns:
            data[y] = [_aggregate(cell[y], spec.aggregation) for cell in bucket.values()]
        out[series] = data
    return out


def _aggregate(values: list[float], how: str) -> float | None:
    if how == "count":
        return float(len(values))
    if not values:
        return None
    if how in ("none", "sum"):
        return float(sum(values))
    if how == "avg":
        return sum(values) / len(values)
    return float(min(values) if how == "min" else max(values))


def _axis_formatter(ax_axis) -> None:
    from matplotlib.ticker import FuncFormatter

    def short(value, _pos):
        magnitude = abs(value)
        for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if magnitude >= limit:
                return f"{value / limit:,.1f}{suffix}"
        return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"

    ax_axis.set_major_formatter(FuncFormatter(short))


def render_chart(spec: ChartSpec, rows: list[dict], path: Path, *, dpi: int = 150) -> tuple[Path | None, dict]:
    """Draw the chart to ``path`` (PNG). Returns (path or None for tables, plotted data)."""
    data = plot_data(spec, rows)
    if spec.type == "table" or not data:
        return None, data
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(8, 4.5))
    try:
        if spec.type == "kpi":
            series = next(iter(data.values()))
            value = series[spec.y[0]][0] if series[spec.y[0]] else None
            ax.axis("off")
            ax.text(0.5, 0.6, fmt_number(value), ha="center", va="center", fontsize=40, weight="bold", color=PALETTE[0])
            ax.text(0.5, 0.25, spec.title or spec.y[0], ha="center", va="center", fontsize=14, color="#444")
        elif spec.type == "pie":
            series = next(iter(data.values()))
            values = [v or 0 for v in series[spec.y[0]]]
            ax.pie(values, labels=series["x"], autopct="%1.1f%%", colors=PALETTE * 4, startangle=90,
                   wedgeprops={"linewidth": 1, "edgecolor": "white"})
            ax.axis("equal")
        else:
            lines = [(s, y) for s in data for y in spec.y]
            categories = list(dict.fromkeys(x for s in data.values() for x in s["x"]))
            positions = {x: i for i, x in enumerate(categories)}
            width = 0.8 / max(1, len(lines))
            for i, (series, y) in enumerate(lines):
                xs = [positions[x] for x in data[series]["x"]]
                ys = [v if v is not None else float("nan") for v in data[series][y]]
                label = " / ".join(filter(None, [series, y if len(spec.y) > 1 or series else ""])) or y
                color = PALETTE[i % len(PALETTE)]
                if spec.type == "line":
                    ax.plot(xs, ys, marker="o", linewidth=2, color=color, label=label)
                else:
                    offset = (i - (len(lines) - 1) / 2) * width
                    ax.bar([p + offset for p in xs], ys, width=width, color=color, label=label)
            ax.set_xticks(range(len(categories)))
            ax.set_xticklabels(categories, rotation=45 if len(categories) > 6 else 0, ha="right" if len(categories) > 6 else "center")
            ax.set_xlabel(spec.x or "")
            ax.set_ylabel(", ".join(spec.y))
            _axis_formatter(ax.yaxis)
            ax.grid(axis="y", alpha=0.3)
            ax.spines[["top", "right"]].set_visible(False)
            if len(lines) > 1:
                ax.legend(frameon=False, fontsize=8)
        if spec.title and spec.type != "kpi":
            ax.set_title(spec.title, fontsize=12, weight="bold")
        fig.tight_layout()
        fig.savefig(path, dpi=dpi)
    finally:
        plt.close(fig)
    return path, data
