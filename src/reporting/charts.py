"""Deterministic charts from a ChartSpec and result rows (matplotlib, no LLM).

``plot_data`` computes exactly the numbers that get drawn; ``render_chart`` draws
them and returns the same data, so Agent D can compare what is plotted against
its own recomputation from the rows.

Plotted data is ``{series label: {"x": [labels], "<key>": [numbers]}}`` for every type:
  most types      keys are the y columns, grouped by x (and series) with the chart's aggregation
  histogram       x = bin labels, key = the y column holding the count of values per bin
  box             one "series" per statistic (low, q1, median, q3, high, outliers), x = the groups
  gantt           x = tasks, keys start / end (day numbers) and duration_days
"""
from __future__ import annotations

import bisect
import math
from pathlib import Path

from ..contracts import ChartSpec
from ..observability import Event, log_event
from .dataset import bin_labels, default_bins, fmt_number, is_number, label_key, to_day
from .geo import locate

PALETTE = ["#2a6fdb", "#e07a1f", "#2e9e6a", "#c23b5a", "#7a5cc7", "#8a8f98", "#d4a417", "#1f9fb5"]
NO_SERIES = ""
BOX_STATS = ("low", "q1", "median", "q3", "high", "outliers")
GANTT_KEYS = ("start", "end", "duration_days")
# types drawn as categories along one axis, one bar / line / band per (series, y) pair
CATEGORICAL = {"bar", "hbar", "grouped_bar", "stacked_bar", "stacked_bar_100", "line", "area", "stacked_area"}
HORIZONTAL = {"hbar", "bullet", "funnel", "gantt"}  # height grows with the number of categories


# --------------------------------------------------------------------------- plotted data
def plot_data(spec: ChartSpec, rows: list[dict]) -> dict[str, dict[str, list]]:
    if spec.type == "table":
        return {}
    if spec.type == "histogram":
        return _histogram_data(spec, rows)
    if spec.type == "box":
        return _box_data(spec, rows)
    if spec.type == "gantt":
        return _gantt_data(spec, rows)
    return _grouped_data(spec, rows)


def _series_of(spec: ChartSpec, row: dict) -> str:
    return label_key(row.get(spec.series)) if spec.series else NO_SERIES


def _grouped_data(spec: ChartSpec, rows: list[dict]) -> dict[str, dict[str, list]]:
    """aggregation "none" plots rows as they are; otherwise rows are grouped by x (and series)."""
    y_columns = list(spec.y)
    groups: dict[str, dict[str, dict[str, list[float]]]] = {}
    for row in rows:
        series = _series_of(spec, row)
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


def histogram_edges(values: list[float], bins: int) -> list[float]:
    low, high = min(values), max(values)
    if low == high:
        return [low, high]
    import numpy as np

    return [float(e) for e in np.linspace(low, high, bins + 1)]


def _histogram_data(spec: ChartSpec, rows: list[dict]) -> dict[str, dict[str, list]]:
    column = spec.y[0]
    groups: dict[str, list[float]] = {}
    for row in rows:
        if is_number(row.get(column)):
            groups.setdefault(_series_of(spec, row), []).append(float(row[column]))
    values = [v for vs in groups.values() for v in vs]
    if not values:
        return {}
    edges = histogram_edges(values, spec.bins or default_bins(len(values)))
    labels, last = bin_labels(edges), len(edges) - 2
    out = {}
    for series, vs in groups.items():
        counts = [0.0] * (last + 1)
        for v in vs:  # bins are [a, b); the last one also holds the maximum
            counts[min(max(bisect.bisect_right(edges, v) - 1, 0), last)] += 1
        out[series] = {"x": labels, column: counts}
    return out


def _quantile(ordered: list[float], q: float) -> float:
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def box_stats(values: list[float]) -> dict[str, float]:
    """Tukey box: quartiles, whiskers at the furthest values within 1.5 IQR, and the outlier count."""
    ordered = sorted(values)
    q1, median, q3 = (_quantile(ordered, q) for q in (0.25, 0.5, 0.75))
    fence_low, fence_high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    inside = [v for v in ordered if fence_low <= v <= fence_high]
    return {"low": inside[0], "q1": q1, "median": median, "q3": q3, "high": inside[-1],
            "outliers": float(len(ordered) - len(inside))}


def _box_groups(spec: ChartSpec, rows: list[dict]) -> dict[str, list[float]]:
    groups: dict[str, list[float]] = {}
    for row in rows:
        if is_number(row.get(spec.y[0])):
            key = label_key(row.get(spec.x)) if spec.x else NO_SERIES
            groups.setdefault(key, []).append(float(row[spec.y[0]]))
    return groups


def _box_data(spec: ChartSpec, rows: list[dict]) -> dict[str, dict[str, list]]:
    groups = _box_groups(spec, rows)
    if not groups:
        return {}
    stats = {key: box_stats(values) for key, values in groups.items()}
    return {name: {"x": list(groups), spec.y[0]: [stats[key][name] for key in groups]} for name in BOX_STATS}


def _gantt_data(spec: ChartSpec, rows: list[dict]) -> dict[str, dict[str, list]]:
    out: dict[str, dict[str, list]] = {}
    for row in rows:
        data = out.setdefault(_series_of(spec, row), {"x": [], "start": [], "end": [], "duration_days": []})
        start, end = to_day(row.get(spec.start)), to_day(row.get(spec.end))
        data["x"].append(label_key(row.get(spec.x)))
        data["start"].append(start)
        data["end"].append(end)
        data["duration_days"].append(end - start if start is not None and end is not None else None)
    return out


# --------------------------------------------------------------------------- drawing helpers
def _short(value: float) -> str:
    magnitude = abs(value)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if magnitude >= limit:
            return f"{value / limit:,.1f}{suffix}"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def _axis_formatter(ax_axis, percent: bool = False) -> None:
    from matplotlib.ticker import FuncFormatter

    ax_axis.set_major_formatter(FuncFormatter(lambda v, _pos: f"{v:.0f}%" if percent else _short(v)))


def _color(i: int) -> str:
    return PALETTE[i % len(PALETTE)]


def _nan(value: float | None) -> float:
    return float("nan") if value is None else value


def _line_label(spec: ChartSpec, series: str, y: str) -> str:
    return " / ".join(filter(None, [series, y if len(spec.y) > 1 or series else ""])) or y


def _matrix(spec: ChartSpec, data: dict, ys: list[str] | None = None):
    """(labels, categories, values[line][category]) for one line per (series, y) pair."""
    ys = ys or list(spec.y)
    lines = [(s, y) for s in data for y in ys]
    categories = list(dict.fromkeys(x for s in data.values() for x in s["x"]))
    values = []
    for series, y in lines:
        by_x = dict(zip(data[series]["x"], data[series][y]))
        values.append([by_x.get(c) for c in categories])
    return [_line_label(spec, s, y) for s, y in lines], categories, values


def _category_axis(ax, categories: list[str], *, horizontal: bool = False) -> None:
    positions = range(len(categories))
    if horizontal:
        ax.set_yticks(positions)
        ax.set_yticklabels(categories)
        ax.invert_yaxis()
        return
    rotate = len(categories) > 6 or max((len(c) for c in categories), default=0) > 12
    ax.set_xticks(positions)
    ax.set_xticklabels(categories, rotation=45 if rotate else 0, ha="right" if rotate else "center")


def _frame(ax, *, value_axis: str = "y") -> None:
    ax.grid(axis=value_axis, alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)


def _legend(ax, n: int, **kwargs) -> None:
    if n > 1:
        ax.legend(frameon=False, fontsize=8, **kwargs)


# --------------------------------------------------------------------------- drawing, by family
def _draw_kpi(ax, spec, data, rows):
    series = next(iter(data.values()))
    value = series[spec.y[0]][0] if series[spec.y[0]] else None
    ax.axis("off")
    ax.text(0.5, 0.6, fmt_number(value), ha="center", va="center", fontsize=40, weight="bold", color=PALETTE[0])
    ax.text(0.5, 0.25, spec.title or spec.y[0], ha="center", va="center", fontsize=14, color="#444")


def _draw_pie(ax, spec, data, rows):
    series = next(iter(data.values()))
    values = [v or 0 for v in series[spec.y[0]]]
    donut = spec.type == "donut"
    ax.pie(values, labels=series["x"], autopct="%1.1f%%", colors=PALETTE * 4, startangle=90,
           pctdistance=0.78 if donut else 0.6,
           wedgeprops={"linewidth": 1, "edgecolor": "white", **({"width": 0.42} if donut else {})})
    if donut:
        ax.text(0, 0, _short(sum(values)), ha="center", va="center", fontsize=16, weight="bold", color="#333")
    ax.axis("equal")


def _draw_categorical(ax, spec, data, rows):
    labels, categories, values = _matrix(spec, data)
    kind, positions = spec.type, list(range(len(categories)))
    horizontal = kind == "hbar"
    if kind == "stacked_area":
        ax.stackplot(positions, *[[v or 0.0 for v in row] for row in values], labels=labels,
                     colors=[_color(i) for i in range(len(values))], alpha=0.85)
    elif kind in ("line", "area"):
        for i, (label, row) in enumerate(zip(labels, values)):
            ys = [_nan(v) for v in row]
            ax.plot(positions, ys, marker="o" if kind == "line" else None, linewidth=2, color=_color(i), label=label)
            if kind == "area":
                ax.fill_between(positions, ys, alpha=0.35 if len(values) == 1 else 0.18, color=_color(i))
    elif kind in ("stacked_bar", "stacked_bar_100"):
        totals = [sum(abs(v or 0) for v in column) for column in zip(*values)]
        above, below = [0.0] * len(categories), [0.0] * len(categories)
        for i, (label, row) in enumerate(zip(labels, values)):
            heights = [(v or 0) / t * 100 if kind == "stacked_bar_100" and t else (v or 0) for v, t in zip(row, totals)]
            bottoms = [a if h >= 0 else b for h, a, b in zip(heights, above, below)]
            ax.bar(positions, heights, bottom=bottoms, width=0.6, color=_color(i), label=label)
            above = [a + max(h, 0) for a, h in zip(above, heights)]
            below = [b + min(h, 0) for b, h in zip(below, heights)]
    else:  # bar, hbar, grouped_bar: side by side
        width = 0.8 / max(1, len(values))
        for i, (label, row) in enumerate(zip(labels, values)):
            offset = [p + (i - (len(values) - 1) / 2) * width for p in positions]
            heights = [_nan(v) for v in row]
            if horizontal:
                ax.barh(offset, heights, height=width, color=_color(i), label=label)
            else:
                ax.bar(offset, heights, width=width, color=_color(i), label=label)
    _category_axis(ax, categories, horizontal=horizontal)
    value_axis = ax.xaxis if horizontal else ax.yaxis
    _axis_formatter(value_axis, percent=kind == "stacked_bar_100")
    if kind == "stacked_bar_100":
        ax.set_ylim(0, 100)
    (ax.set_ylabel if horizontal else ax.set_xlabel)(spec.x or "")
    (ax.set_xlabel if horizontal else ax.set_ylabel)("share of total" if kind == "stacked_bar_100" else ", ".join(spec.y))
    _frame(ax, value_axis="x" if horizontal else "y")
    _legend(ax, len(values))


def _draw_bullet(ax, spec, data, rows):
    series = next(iter(data.values()))
    actual_column, target_column = spec.y[0], spec.y[1]
    categories = series["x"]
    actual = [v or 0 for v in series[actual_column]]
    target = [v for v in series[target_column]]
    scale = max([abs(v) for v in actual + [t or 0 for t in target]] or [1]) * 1.15
    for i, (a, t) in enumerate(zip(actual, target)):
        for share, shade in ((1.0, "#e6e9ee"), (0.75, "#d5dae2"), (0.5, "#c3c9d3")):  # qualitative bands
            ax.barh(i, scale * share, height=0.7, color=shade, zorder=1)
        ax.barh(i, a, height=0.28, color=PALETTE[0], zorder=2, label=actual_column if i == 0 else None)
        if t is not None:
            ax.plot([t, t], [i - 0.3, i + 0.3], color="#222", linewidth=3, zorder=3,
                    label=target_column if i == 0 else None)
    _category_axis(ax, categories, horizontal=True)
    _axis_formatter(ax.xaxis)
    ax.set_xlim(0, scale)
    _frame(ax, value_axis="x")
    ax.legend(frameon=False, fontsize=8, loc="lower right")


def _draw_combo(ax, spec, data, rows):
    labels, categories, values = _matrix(spec, data)
    positions = list(range(len(categories)))
    ax.bar(positions, [_nan(v) for v in values[0]], width=0.6, color=PALETTE[0], label=labels[0])
    ax.set_ylabel(spec.y[0])
    _axis_formatter(ax.yaxis)
    other = ax.twinx()
    for i, (label, row) in enumerate(zip(labels[1:], values[1:]), start=1):
        other.plot(positions, [_nan(v) for v in row], marker="o", linewidth=2, color=_color(i), label=label)
    other.set_ylabel(", ".join(spec.y[1:]))
    _axis_formatter(other.yaxis)
    other.spines[["top"]].set_visible(False)
    _category_axis(ax, categories)
    ax.set_xlabel(spec.x or "")
    ax.spines[["top"]].set_visible(False)
    ax.grid(axis="y", alpha=0.3)
    handles = ax.get_legend_handles_labels()[0] + other.get_legend_handles_labels()[0]
    ax.legend(handles, [h.get_label() for h in handles], frameon=False, fontsize=8, loc="upper left")


def _draw_waterfall(ax, spec, data, rows):
    series = next(iter(data.values()))
    steps = [v or 0 for v in series[spec.y[0]]]
    running, bottoms = 0.0, []
    for step in steps:
        bottoms.append(running if step >= 0 else running + step)
        running += step
    positions = list(range(len(steps) + 1))
    ax.bar(positions[:-1], [abs(s) for s in steps], bottom=bottoms, width=0.6,
           color=["#2e9e6a" if s >= 0 else "#c23b5a" for s in steps])
    ax.bar(positions[-1], running, width=0.6, color=PALETTE[0])
    level = 0.0
    for i, step in enumerate(steps):  # connectors between the bars
        level += step
        ax.plot([i + 0.3, i + 0.7], [level, level], color="#888", linewidth=0.8)
    for i, (step, bottom) in enumerate(zip(steps, bottoms)):
        ax.text(i, bottom + abs(step), _short(step), ha="center", va="bottom", fontsize=8)
    ax.text(positions[-1], max(running, 0), _short(running), ha="center", va="bottom", fontsize=8, weight="bold")
    ax.axhline(0, color="#888", linewidth=0.8)
    _category_axis(ax, series["x"] + ["Total"])
    _axis_formatter(ax.yaxis)
    ax.set_ylabel(spec.y[0])
    _frame(ax)


def _draw_gantt(ax, spec, data, rows):
    import matplotlib.dates as mdates
    from datetime import date

    is_date = any(isinstance(r.get(spec.start), str) for r in rows)
    convert = (lambda d: mdates.date2num(date.fromordinal(int(d)))) if is_date else (lambda d: d)
    tasks: list[str] = []
    for i, (series, values) in enumerate(data.items()):
        for task, start, end in zip(values["x"], values["start"], values["end"]):
            if start is None or end is None:
                continue
            tasks.append(task)
            left = convert(start)
            ax.barh(len(tasks) - 1, convert(end) - left, left=left, height=0.55, color=_color(i),
                    label=series if series and task == values["x"][0] else None)
    _category_axis(ax, tasks, horizontal=True)
    if is_date:
        locator = mdates.AutoDateLocator(maxticks=8)
        ax.xaxis.set_major_locator(locator)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
    _frame(ax, value_axis="x")
    _legend(ax, len(data))


def _worst(row: list[float], side: float) -> float:
    total = sum(row)
    if total <= 0 or side <= 0:
        return math.inf
    return max(max(side * side * r / (total * total), total * total / (side * side * r)) for r in row if r > 0)


def squarify(values: list[float], x: float, y: float, w: float, h: float) -> list[tuple[float, float, float, float]]:
    """Squarified treemap layout (Bruls et al.): one (x, y, w, h) per value, in the input order."""
    order = sorted(range(len(values)), key=lambda i: -values[i])
    total = sum(values[i] for i in order) or 1.0
    areas = [values[i] * w * h / total for i in order]
    rects: list[tuple[float, float, float, float]] = []
    while areas:
        side = min(w, h)
        row, count = [areas[0]], 1
        while count < len(areas) and _worst(row + [areas[count]], side) <= _worst(row, side):
            row.append(areas[count])
            count += 1
        areas, size = areas[count:], sum(row)
        if w >= h:  # a column on the left
            width, top = (size / h if h else 0), y
            for area in row:
                rects.append((x, top, width, area / width if width else 0))
                top += rects[-1][3]
            x, w = x + width, w - width
        else:  # a row along the bottom
            height, left = (size / w if w else 0), x
            for area in row:
                rects.append((left, y, area / height if height else 0, height))
                left += rects[-1][2]
            y, h = y + height, h - height
    out: list = [None] * len(values)
    for i, rect in zip(order, rects):
        out[i] = rect
    return out


def _lighten(color: str, amount: float) -> tuple:
    from matplotlib.colors import to_rgb

    return tuple(c + (1 - c) * amount for c in to_rgb(color))


def _draw_treemap(ax, spec, data, rows):
    from matplotlib.patches import Rectangle

    y = spec.y[0]
    groups = [(s, [(x, v) for x, v in zip(d["x"], d[y]) if v and v > 0]) for s, d in data.items()]
    groups = [(s, items) for s, items in groups if items]
    totals = [sum(v for _, v in items) for _, items in groups]
    grand = sum(totals) or 1.0
    for g, ((series, items), outer) in enumerate(zip(groups, squarify(totals, 0, 0, 1, 1))):
        ox, oy, ow, oh = outer
        for c, ((label, value), (x, y0, w, h)) in enumerate(zip(items, squarify([v for _, v in items], *outer))):
            color = _lighten(_color(g if spec.series else c), 0.15 * (c % 3) if spec.series else 0)
            ax.add_patch(Rectangle((x, y0), w, h, facecolor=color, edgecolor="white", linewidth=1.5))
            if w * h > 0.012:
                ax.text(x + w / 2, y0 + h / 2, f"{label}\n{_short(value)}\n{value / grand:.0%}", ha="center",
                        va="center", fontsize=8 if w * h > 0.04 else 6, color="white", weight="bold")
        if spec.series:
            ax.add_patch(Rectangle((ox, oy), ow, oh, fill=False, edgecolor="#222", linewidth=2))
            ax.text(ox + 0.005, oy + oh - 0.005, series, ha="left", va="top", fontsize=8, color="#111",
                    weight="bold", bbox={"facecolor": "white", "alpha": 0.7, "pad": 1, "linewidth": 0})
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")


def _draw_sunburst(ax, spec, data, rows):
    y = spec.y[0]
    parents = [(s, [(x, v or 0) for x, v in zip(d["x"], d[y])]) for s, d in data.items()]
    inner = [sum(v for _, v in items) for _, items in parents]
    outer_values, outer_labels, outer_colors = [], [], []
    for p, (_, items) in enumerate(parents):
        for c, (label, value) in enumerate(items):
            outer_values.append(value)
            outer_labels.append(label if value / (sum(inner) or 1) >= 0.03 else "")
            outer_colors.append(_lighten(_color(p), 0.25 + 0.5 * c / max(1, len(items))))
    ax.pie(inner, radius=0.62, labels=[s for s, _ in parents], labeldistance=0.45, colors=[_color(i) for i in range(len(parents))],
           wedgeprops={"width": 0.62, "edgecolor": "white"}, startangle=90, counterclock=False,
           textprops={"color": "white", "fontsize": 8, "weight": "bold"})
    ax.pie(outer_values, radius=1.0, labels=outer_labels, labeldistance=1.05, colors=outer_colors,
           wedgeprops={"width": 0.38, "edgecolor": "white"}, startangle=90, counterclock=False, textprops={"fontsize": 8})
    ax.axis("equal")


def _draw_histogram(ax, spec, data, rows):
    labels = next(iter(data.values()))["x"]
    width = 0.95 / max(1, len(data))
    for i, (series, values) in enumerate(data.items()):
        offset = (i - (len(data) - 1) / 2) * width
        ax.bar([p + offset for p in range(len(labels))], values[spec.y[0]], width=width, color=_color(i),
               label=series or spec.y[0], edgecolor="white")
    _category_axis(ax, labels)
    ax.set_xlabel(spec.y[0])
    ax.set_ylabel("number of rows")
    _frame(ax)
    _legend(ax, len(data))


def _draw_box(ax, spec, data, rows):
    y = spec.y[0]
    groups = _box_groups(spec, rows)
    keys = data["median"]["x"]
    stats = []
    for i, key in enumerate(keys):
        low, high = data["low"][y][i], data["high"][y][i]
        stats.append({"label": key or y, "med": data["median"][y][i], "q1": data["q1"][y][i], "q3": data["q3"][y][i],
                      "whislo": low, "whishi": high, "fliers": [v for v in groups.get(key, []) if v < low or v > high]})
    parts = ax.bxp(stats, patch_artist=True, showfliers=True)
    for i, box in enumerate(parts["boxes"]):
        box.set_facecolor(_lighten(_color(i), 0.45))
        box.set_edgecolor(_color(i))
    for median in parts["medians"]:
        median.set_color("#222")
    if len(keys) > 6:
        ax.tick_params(axis="x", labelrotation=45)
    ax.set_xlabel(spec.x or "")
    ax.set_ylabel(y)
    _axis_formatter(ax.yaxis)
    _frame(ax)


def _draw_scatter(ax, spec, data, rows):
    bubble = spec.type == "bubble"
    sizes_all = [v for d in data.values() for v in (d[spec.y[1]] if bubble else []) if v is not None]
    biggest = max(sizes_all or [1]) or 1
    for i, (series, values) in enumerate(data.items()):
        xs = [float(x) for x in values["x"]]
        ys = [_nan(v) for v in values[spec.y[0]]]
        sizes = [30 + 1200 * (v or 0) / biggest for v in values[spec.y[1]]] if bubble else 36
        ax.scatter(xs, ys, s=sizes, color=_color(i), alpha=0.6 if bubble else 0.85, edgecolor="white",
                   label=series or None)
    ax.set_xlabel(spec.x or "")
    ax.set_ylabel(spec.y[0] + (f"  (size: {spec.y[1]})" if bubble else ""))
    _axis_formatter(ax.xaxis)
    _axis_formatter(ax.yaxis)
    ax.grid(alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    _legend(ax, len(data))


def _draw_heatmap(ax, spec, data, rows):
    y = spec.y[0]
    row_labels = list(data)
    columns = list(dict.fromkeys(x for d in data.values() for x in d["x"]))
    grid = []
    for series in row_labels:
        by_x = dict(zip(data[series]["x"], data[series][y]))
        grid.append([_nan(by_x.get(c)) for c in columns])
    flat = [v for row in grid for v in row if not math.isnan(v)]
    diverging = flat and min(flat) < 0 < max(flat)
    limit = max(abs(v) for v in flat) if flat else 1
    image = ax.imshow(grid, cmap="RdBu" if diverging else "Blues", aspect="auto",
                      vmin=-limit if diverging else None, vmax=limit if diverging else None)
    if len(columns) * len(row_labels) <= 150:
        top = max(flat) if flat else 0
        for r, row in enumerate(grid):
            for c, value in enumerate(row):
                if not math.isnan(value):
                    dark = abs(value) > 0.6 * (limit if diverging else top)
                    ax.text(c, r, _short(value), ha="center", va="center", fontsize=7, color="white" if dark else "#222")
    ax.set_xticks(range(len(columns)))
    ax.set_xticklabels(columns, rotation=45 if len(columns) > 6 else 0, ha="right" if len(columns) > 6 else "center")
    ax.set_yticks(range(len(row_labels)))
    ax.set_yticklabels(row_labels)
    ax.set_xlabel(spec.x or "")
    ax.set_ylabel(spec.series or "")
    colorbar = ax.figure.colorbar(image, ax=ax, fraction=0.04)
    _axis_formatter(colorbar.ax.yaxis)
    colorbar.set_label(y)


def _draw_funnel(ax, spec, data, rows):
    series = next(iter(data.values()))
    stages, values = series["x"], [v or 0 for v in series[spec.y[0]]]
    widest = max(values or [1]) or 1
    for i, value in enumerate(values):
        ax.barh(i, value, left=(widest - value) / 2, height=0.75, color=_lighten(PALETTE[0], 0.12 * i))
        share = f"  ({value / values[0]:.0%} of first)" if i and values[0] else ""
        ax.text(widest / 2, i, f"{stages[i]}: {_short(value)}{share}", ha="center", va="center", fontsize=9,
                color="white" if value > 0.35 * widest else "#222", weight="bold")
    ax.set_ylim(len(values) - 0.5, -0.5)
    ax.axis("off")


def _draw_sankey(ax, spec, data, rows):
    from matplotlib.patches import PathPatch, Rectangle
    from matplotlib.path import Path as MPath

    y = spec.y[0]
    flows = [(source, target, value) for source, d in data.items() for target, value in zip(d["x"], d[y])
             if value and value > 0 and source != target]
    nodes = list(dict.fromkeys(n for s, t, _ in flows for n in (s, t)))
    level = {n: 0 for n in nodes}
    for _ in range(len(nodes)):  # longest path from a source; bounded, so a cycle cannot loop forever
        for source, target, _v in flows:
            level[target] = max(level[target], min(level[source] + 1, len(nodes)))
    size = {n: max(sum(v for s, _, v in flows if s == n), sum(v for _, t, v in flows if t == n)) for n in nodes}
    columns = sorted(set(level.values()))
    gap = 0.03
    scale = min((1 - gap * (sum(1 for n in nodes if level[n] == c) - 1)) / sum(size[n] for n in nodes if level[n] == c)
                for c in columns)
    node_x = {n: columns.index(level[n]) / max(1, len(columns) - 1) * 0.86 for n in nodes}
    node_y, color = {}, {}
    for c in columns:
        top = 1.0
        for n in [n for n in nodes if level[n] == c]:
            node_y[n] = top
            top -= size[n] * scale + gap
    for i, n in enumerate(nodes):
        color[n] = _color(i)
        x, top, height = node_x[n], node_y[n], size[n] * scale
        ax.add_patch(Rectangle((x, top - height), 0.025, height, facecolor=color[n], edgecolor="none"))
        right = level[n] == columns[-1]
        ax.text(x - 0.01 if right else x + 0.035, top - height / 2, f"{n} ({_short(size[n])})", va="center",
                ha="right" if right else "left", fontsize=8)
    out_used, in_used = {n: 0.0 for n in nodes}, {n: 0.0 for n in nodes}
    for source, target, value in flows:
        height = value * scale
        x0, x1 = node_x[source] + 0.025, node_x[target]
        y0 = node_y[source] - out_used[source]
        y1 = node_y[target] - in_used[target]
        out_used[source] += height
        in_used[target] += height
        middle = (x0 + x1) / 2
        vertices = [(x0, y0), (middle, y0), (middle, y1), (x1, y1), (x1, y1 - height),
                    (middle, y1 - height), (middle, y0 - height), (x0, y0 - height), (x0, y0)]
        codes = [MPath.MOVETO, MPath.CURVE4, MPath.CURVE4, MPath.CURVE4, MPath.LINETO,
                 MPath.CURVE4, MPath.CURVE4, MPath.CURVE4, MPath.CLOSEPOLY]
        ax.add_patch(PathPatch(MPath(vertices, codes), facecolor=color[source], alpha=0.35, edgecolor="none"))
    ax.set_xlim(-0.02, 1.0)
    ax.set_ylim(min([node_y[n] - size[n] * scale for n in nodes] or [0]) - 0.02, 1.02)
    ax.axis("off")


def map_points(spec: ChartSpec, rows: list[dict], labels: list[str]) -> dict[str, tuple[float, float] | None]:
    """(lat, lon) per plotted location: the mean of the lat / lon columns, else a known country / region."""
    if spec.lat and spec.lon:
        sums: dict[str, list[float]] = {}
        for row in rows:
            lat, lon = row.get(spec.lat), row.get(spec.lon)
            if is_number(lat) and is_number(lon):
                acc = sums.setdefault(label_key(row.get(spec.x)), [0.0, 0.0, 0])
                acc[0], acc[1], acc[2] = acc[0] + lat, acc[1] + lon, acc[2] + 1
        return {k: ((v[0] / v[2], v[1] / v[2]) if (v := sums.get(k)) else None) for k in labels}
    return {k: locate(k) for k in labels}


def _draw_map(ax, spec, data, rows):
    series = next(iter(data.values()))
    labels, values = series["x"], series[spec.y[0]]
    points = map_points(spec, rows, labels)
    shown = [(k, points[k], v) for k, v in zip(labels, values) if points.get(k) and v is not None]
    biggest = max([abs(v) for _, _, v in shown] or [1]) or 1
    lats = [p[0] for _, p, _ in shown]
    lons = [p[1] for _, p, _ in shown]
    scatter = ax.scatter(lons, lats, s=[60 + 1400 * abs(v) / biggest for _, _, v in shown],
                         c=[v for _, _, v in shown], cmap="viridis", alpha=0.75, edgecolor="white", zorder=3)
    for k, (lat, lon), v in shown:
        ax.annotate(f"{k}: {_short(v)}", (lon, lat), fontsize=8, ha="left", va="center", zorder=4,
                    xytext=(4 + 10 * abs(v) / biggest, 0), textcoords="offset points")
    pad = 12
    ax.set_xlim(max(-180, min(lons or [-180]) - pad * 2), min(180, max(lons or [180]) + pad * 2))
    ax.set_ylim(max(-60, min(lats or [-60]) - pad), min(85, max(lats or [85]) + pad))
    ax.set_facecolor("#eef3f8")
    ax.grid(color="white", linewidth=1)
    ax.set_xlabel("longitude")
    ax.set_ylabel("latitude")
    ax.set_aspect("equal", adjustable="datalim")
    colorbar = ax.figure.colorbar(scatter, ax=ax, fraction=0.03)
    _axis_formatter(colorbar.ax.yaxis)
    colorbar.set_label(spec.y[0])


DRAW = {
    "kpi": _draw_kpi, "pie": _draw_pie, "donut": _draw_pie, "bullet": _draw_bullet, "combo": _draw_combo,
    "waterfall": _draw_waterfall, "gantt": _draw_gantt, "treemap": _draw_treemap, "sunburst": _draw_sunburst,
    "histogram": _draw_histogram, "box": _draw_box, "scatter": _draw_scatter, "bubble": _draw_scatter,
    "heatmap": _draw_heatmap, "funnel": _draw_funnel, "sankey": _draw_sankey, "map": _draw_map,
    **{kind: _draw_categorical for kind in CATEGORICAL},
}


def _figure_size(spec: ChartSpec, data: dict) -> tuple[float, float]:
    if spec.type in HORIZONTAL or spec.type == "heatmap":
        count = len(set(x for d in data.values() for x in d["x"])) if spec.type != "heatmap" else len(data)
        return (8, min(9.0, max(3.2, 0.42 * count + 1.6)))
    if spec.type in ("treemap", "sankey", "map", "sunburst"):
        return (9, 5.5)
    return (8, 4.5)


def render_chart(spec: ChartSpec, rows: list[dict], path: Path, *, dpi: int = 150) -> tuple[Path | None, dict]:
    """Draw the chart to ``path`` (PNG). Returns (path or None for tables, plotted data)."""
    data = plot_data(spec, rows)
    if spec.type == "table" or not data:
        return None, data
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=_figure_size(spec, data))
    try:
        DRAW[spec.type](ax, spec, data, rows)
        if spec.title and spec.type != "kpi":
            ax.set_title(spec.title, fontsize=12, weight="bold")
        fig.tight_layout()
        fig.savefig(path, dpi=dpi)
    finally:
        plt.close(fig)
    return path, data


def render_charts(charts: list[ChartSpec], rows: list[dict], directory: Path, stem: str, *,
                  dpi: int = 150) -> tuple[list[Path | None], list[dict]]:
    """Draw every chart of a report: ``<stem>.png`` for the main one, ``<stem>_2.png`` ... for the others.

    Returns (paths, plotted data), one entry per chart in order. A chart whose spec does not fit the data
    is not drawn (path None, nothing plotted) instead of stopping the others; the verifier reports it.
    """
    paths: list[Path | None] = []
    plotted: list[dict] = []
    for index, chart in enumerate(charts):
        name = f"{stem}.png" if index == 0 else f"{stem}_{index + 1}.png"
        try:
            path, data = render_chart(chart, rows, directory / name, dpi=dpi)
        except (KeyError, ValueError, TypeError, IndexError, ZeroDivisionError) as error:
            path, data = None, {}
            log_event(Event.VISUALIZER_COMPLETED, f"chart {index + 1} not drawn: {error}", outcome="warn")
        paths.append(path)
        plotted.append(data)
    return paths, plotted
