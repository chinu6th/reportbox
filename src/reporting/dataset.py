"""Deterministic facts about a query result (no LLM).

Used by Agent C (facts shown to the LLM so it quotes real numbers), by Agent D
(the set of values a report is allowed to state) and by the exporters.
Rows are JSON-native (numbers, ISO-date strings, text), as produced by the DB service.
"""
from __future__ import annotations

import calendar
import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ][\d:.+\-Z]*)?$")
MONTH_NAMES = {i: (calendar.month_name[i], calendar.month_abbr[i]) for i in range(1, 13)}


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def column_kind(rows: list[dict], column: str) -> str:
    """numeric | date | text | empty."""
    values = [row.get(column) for row in rows if row.get(column) is not None]
    if not values:
        return "empty"
    if all(is_number(v) for v in values):
        return "numeric"
    if all(isinstance(v, str) and ISO_DATE.match(v) for v in values):
        return "date"
    return "text"


def is_identifier(column: str) -> bool:
    name = column.lower()
    return name == "id" or name.endswith("_id")


def fmt_number(value: Any) -> str:
    if not is_number(value):
        return "" if value is None else str(value)
    if float(value).is_integer() and abs(value) < 1e15:
        return f"{int(value):,}"
    return f"{value:,.2f}"


def readable(value: float) -> str:
    """12345678.9 -> '12.35 million' (helps the LLM quote numbers the verifier can trace)."""
    magnitude = abs(value)
    for limit, word in ((1e9, "billion"), (1e6, "million"), (1e3, "thousand")):
        if magnitude >= limit:
            return f"{value / limit:,.2f} {word}"
    return fmt_number(round(value, 2))


CALENDAR_PARTS = {"year", "month", "day", "quarter", "week"}


def is_calendar_part(column: str) -> bool:
    name = column.lower()
    return name in CALENDAR_PARTS or any(name.endswith("_" + part) for part in CALENDAR_PARTS)


def fmt_cell(column: str, value: Any) -> str:
    """Table formatting: amounts get separators; ids, years and months do not (2024, not 2,024)."""
    if is_number(value) and (is_identifier(column) or is_calendar_part(column)):
        return label_key(value)
    return fmt_number(value)


def label_key(value: Any) -> str:
    """How a category value is shown on a chart axis and matched in text."""
    if value is None:
        return ""
    if is_number(value):
        return str(int(value)) if float(value).is_integer() else f"{value:g}"
    return str(value)


def row_label(row: dict, column: str | None) -> str:
    if not column:
        return ""
    return label_key(row.get(column))


@dataclass
class ColumnStats:
    name: str
    kind: str
    count: int = 0
    total: float | None = None
    mean: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    argmin: str = ""
    argmax: str = ""
    distinct: int = 0


@dataclass
class DatasetProfile:
    columns: list[str]
    row_count: int
    truncated: bool
    stats: dict[str, ColumnStats] = field(default_factory=dict)
    label_column: str | None = None
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    # {(category column, measure column): {category value: sum}} - only when 2+ category columns exist,
    # e.g. a measure by two categories -> its total per value of each category
    subtotals: dict[tuple[str, str], dict[str, float]] = field(default_factory=dict)

    def kinds(self) -> dict[str, str]:
        return {name: s.kind for name, s in self.stats.items()}

    def numeric_columns(self, include_ids: bool = False) -> list[str]:
        return [c for c in self.columns if self.stats[c].kind == "numeric" and (include_ids or not is_identifier(c))]

    def facts_text(self) -> str:
        """Plain-text fact sheet for the visualizer prompt."""
        lines = [f"rows: {self.row_count}" + (" (TRUNCATED - totals would be incomplete)" if self.truncated else "")]
        label = self.label_column
        for column in self.columns:
            s = self.stats[column]
            if s.kind == "numeric" and not is_identifier(column) and s.count:
                where = (lambda arg: f" at {label}={arg}" if label and arg else "")
                lines.append(
                    f"{column}: sum={fmt_number(s.total)} ({readable(s.total)}); avg={fmt_number(s.mean)} "
                    f"({readable(s.mean)}); min={fmt_number(s.minimum)} ({readable(s.minimum)}){where(s.argmin)}; "
                    f"max={fmt_number(s.maximum)} ({readable(s.maximum)}){where(s.argmax)}"
                )
            elif s.kind in ("text", "date") and not is_identifier(column) and self.counts.get(column):
                top = sorted(self.counts[column].items(), key=lambda kv: -kv[1])[:10]
                lines.append(f"{column}: {s.distinct} distinct value(s); rows per value: "
                             + ", ".join(f"{k}={n}" for k, n in top))
            elif s.kind in ("text", "date") or is_identifier(column):
                lines.append(f"{column}: {s.distinct} distinct value(s) ({s.kind})")
        for (category, measure), sums in self.subtotals.items():
            top = sorted(sums.items(), key=lambda kv: -abs(kv[1]))[:10]
            lines.append(f"subtotal of {measure} per {category}: "
                         + ", ".join(f"{k}={fmt_number(round(v, 2))} ({readable(v)})" for k, v in top))
        return "\n".join(lines)


def value_counts(rows: list[dict], column: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        if row.get(column) is not None:
            key = label_key(row.get(column))
            counts[key] = counts.get(key, 0) + 1
    return counts


def pick_label_column(rows: list[dict], columns: list[str]) -> str | None:
    """The column that names each row: the first text/date/identifier column with unique values,
    else the first text/date column, else the first identifier column."""
    kinds = {c: column_kind(rows, c) for c in columns}
    labels = [c for c in columns if kinds[c] in ("text", "date") or is_identifier(c)]
    unique = [c for c in labels if len({label_key(r.get(c)) for r in rows}) == len(rows)]
    text = [c for c in labels if kinds[c] in ("text", "date")]
    return (unique or text or labels or [None])[0]


def profile(rows: list[dict], columns: list[str] | None = None, *, truncated: bool = False,
            label_column: str | None = None) -> DatasetProfile:
    columns = list(columns if columns is not None else (rows[0] if rows else []))
    label = label_column or pick_label_column(rows, columns)
    result = DatasetProfile(columns=columns, row_count=len(rows), truncated=truncated, label_column=label)
    for column in columns:
        kind = column_kind(rows, column)
        stats = ColumnStats(column, kind)
        values = [row.get(column) for row in rows if row.get(column) is not None]
        stats.count = len(values)
        stats.distinct = len({str(v) for v in values})
        if kind == "numeric" and values:
            stats.total = float(sum(values))
            stats.mean = stats.total / len(values)
            low = min(range(len(rows)), key=lambda i: rows[i][column] if is_number(rows[i].get(column)) else math.inf)
            high = max(range(len(rows)), key=lambda i: rows[i][column] if is_number(rows[i].get(column)) else -math.inf)
            stats.minimum, stats.maximum = float(rows[low][column]), float(rows[high][column])
            stats.argmin, stats.argmax = row_label(rows[low], label), row_label(rows[high], label)
        if kind in ("text", "date") and not is_identifier(column):
            result.counts[column] = value_counts(rows, column)
        result.stats[column] = stats
    categories = [c for c in columns if result.stats[c].kind in ("text", "date") and not is_identifier(c)]
    if len(categories) >= 2:
        for category in categories:
            for measure in result.numeric_columns():
                sums: dict[str, float] = {}
                for row in rows:
                    if is_number(row.get(measure)):
                        key = label_key(row.get(category))
                        sums[key] = sums.get(key, 0.0) + float(row[measure])
                result.subtotals[(category, measure)] = sums
    return result


def date_labels(value: str) -> list[str]:
    """'2024-03-31' -> ['2024-03-31', 'March 2024', 'Mar 2024', '31 March 2024', 'March 31, 2024']."""
    year, month, day = int(value[:4]), int(value[5:7]), int(value[8:10])
    full, short = MONTH_NAMES[month]
    return [value[:10], f"{full} {year}", f"{short} {year}", f"{day} {full} {year}", f"{full} {day}, {year}"]


# --------------------------------------------------------------------------- PII masking
def mask_rows(rows: list[dict], columns: list[str], mode: str) -> list[dict]:
    """Replace text values of PII-derived columns. Numbers (e.g. COUNT(name)) are left alone."""
    if not columns or mode == "none":
        return rows

    def mask(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if mode == "redact":
            return "[masked]"
        return "masked-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:6]

    masked_set = set(columns)
    return [{k: (mask(v) if k in masked_set else v) for k, v in row.items()} for row in rows]


# --------------------------------------------------------------------------- chart helpers
# Shared by the chart code and the verifier: formatting and conventions only. Each side computes the
# plotted values on its own, so a wrong number on a chart is still caught.
def default_bins(count: int) -> int:
    """Histogram bins when the chart does not set them: Sturges' rule, kept between 5 and 20."""
    return max(5, min(20, math.ceil(math.log2(max(count, 1))) + 1))


def bin_labels(edges: list[float]) -> list[str]:
    """'0-10', '10-20', ... one label per bin; [5, 5] (all values equal) gives one bin '5'."""
    if len(edges) == 2 and edges[0] == edges[1]:
        return [_edge(edges[0])]
    return [f"{_edge(a)}-{_edge(b)}" for a, b in zip(edges, edges[1:])]


def _edge(value: float) -> str:
    magnitude = abs(value)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if magnitude >= limit:
            return f"{value / limit:,.3g}{suffix}"
    return f"{value:,.3g}" if not float(value).is_integer() else f"{int(value):,}"


def to_day(value: Any) -> float | None:
    """A gantt bound as a number: an ISO date becomes its day number (date.toordinal); a number stays."""
    if is_number(value):
        return float(value)
    if isinstance(value, str) and ISO_DATE.match(value):
        from datetime import date

        return float(date.fromisoformat(value[:10]).toordinal())
    return None
