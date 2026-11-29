"""Deterministic report verification (Agent D's checks; no LLM).

Every number a report states must be traceable to the data, every plotted value
must equal an independent recomputation from the rows, and ranking claims must
name the right entity. Lives in ``reporting`` (not ``agents``) so the PROD runtime
can reuse it without importing any LLM code.

Checks:
  dataset_complete   the result was not truncated (totals would be wrong)
  empty_result       no insights are drawn from an empty result
  columns_exist      chart x / y / series and table columns exist; y columns are numeric
  chart_shape        the chart type fits the spec (axes, one value for kpi/pie, no repeated x without aggregation)
  chart_values       plotted values equal an independent (pandas) recomputation from the rows
  row_limit          row count respects the requirement's limit
  ordering           rows are sorted as the requirement asks (when the sort term matches a column)
  numbers_traceable  every number in title, summary, insights and chart title matches a value derived from the data
                     (cells, column sum/avg/min/max/count, differences, shares, rows per category, date parts,
                     numbers in the request); anything else, including made-up counts, fails
  claimed_values     every claimed value of every insight matches a value derived from the data
  ranking_claims     "X is the highest/lowest" names the real top/bottom entity
  entity_values      a number stated next to one entity is that entity's value, not another row's
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from ..contracts import ReportSpec, Requirement, VerificationCheck, VerificationResult
from .dataset import (
    ISO_DATE,
    MONTH_NAMES,
    DatasetProfile,
    date_labels,
    value_counts,
    is_identifier,
    is_number,
    label_key,
    profile,
)

NUMBER = re.compile(
    r"(?<![\w.])(?P<neg>[-−])?(?:[$€£]\s?|(?:CHF|USD|EUR|GBP)\s?)?"
    r"(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"(?:\s?(?P<unit>%|percent\b|per\s?cent\b|bn\b|billion\b|b\b|mn\b|million\b|m\b|k\b|thousand\b))?",
    re.IGNORECASE,
)
MULTIPLIER = {"bn": 1e9, "billion": 1e9, "b": 1e9, "mn": 1e6, "million": 1e6, "m": 1e6, "k": 1e3, "thousand": 1e3}
# "one" is left out: it is mostly a pronoun ("the largest one"), not a count
WORDS = ["two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"]
NUMBER_WORDS = {word: float(i + 2) for i, word in enumerate(WORDS)}
NUMBER_WORDS.update({w: float(v) for w, v in (("thirty", 30), ("forty", 40), ("fifty", 50), ("sixty", 60),
                                              ("seventy", 70), ("eighty", 80), ("ninety", 90), ("hundred", 100),
                                              ("dozen", 12))})
NUMBER_WORD = re.compile(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", re.IGNORECASE)
ISO_IN_TEXT = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+)?\b")
QUARTER = re.compile(r"\b(?:Q[1-4]|H[12]|FY\d{2,4})\b", re.IGNORECASE)
PSEUDONYM = re.compile(r"masked-[0-9a-f]{6}|\[masked\]", re.IGNORECASE)  # masked personal data: a label, not a number
# "highest negative NNA" / "largest outflow" rank by size (absolute value), not by signed value
NEGATIVE_CONTEXT = re.compile(r"\b(negative|outflows?|loss(es)?|declines?|deficits?|drops?|withdrawals?)\b", re.IGNORECASE)
SENTENCE = re.compile(r"(?<=[.!?;])\s+")
MAX_WORDS = re.compile(r"\b(highest|largest|biggest|greatest|maximum|peak(?:ed|s)?|lead(?:s|ing)?|tops|top(?!\s*\d)|"
                       r"ranks?\s+first|number\s+one|strongest|best)\b", re.IGNORECASE)
MIN_WORDS = re.compile(r"\b(lowest|smallest|least|minimum|bottom|weakest|worst|trough)\b", re.IGNORECASE)
NOT_FIRST = re.compile(r"\b(second|third|fourth|fifth|2nd|3rd|4th|5th|next)[-\s]+(highest|largest|biggest|greatest|"
                       r"lowest|smallest|best|worst|strongest|weakest)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Number:
    text: str
    value: float
    half_unit: float      # the displayed precision: "12.3 million" may stand for anything within +-0.05 million
    percent: bool


def extract_numbers(text: str) -> list[Number]:
    """Numbers as written in prose ('12.3 million', '45%', '1,234,567.89', 'nine'). ISO dates and Q1/H2 are skipped."""
    cleaned = QUARTER.sub(" ", ISO_IN_TEXT.sub(" ", PSEUDONYM.sub(" ", text or "")))
    numbers = []
    for match in NUMBER.finditer(cleaned):
        decimals = match.group("dec") or ""
        unit = (match.group("unit") or "").lower().replace(" ", "")
        value = float(match.group("int").replace(",", "") + decimals)
        percent = unit == "%" or unit.startswith("per")
        multiplier = 1.0 if percent or not unit else MULTIPLIER.get(unit, 1.0)
        step = 10 ** -(len(decimals) - 1) if decimals else 1.0
        sign = -1.0 if match.group("neg") else 1.0
        numbers.append(Number(match.group(0).strip(), sign * value * multiplier, step * multiplier / 2, percent))
    for match in NUMBER_WORD.finditer(cleaned):  # "nine out of ten customers" is a claim too
        numbers.append(Number(match.group(0), NUMBER_WORDS[match.group(0).lower()], 0.0, False))
    return numbers


def _close(claimed: float, candidate: float, half_unit: float, tolerance: float) -> bool:
    return abs(abs(claimed) - abs(candidate)) <= max(tolerance * abs(candidate), half_unit, 1e-9)


class _Values:
    """A set of numbers with tolerant membership."""

    def __init__(self, values: Iterable[float] = ()) -> None:
        self.values = sorted({round(abs(float(v)), 9) for v in values if v is not None})

    def add(self, values: Iterable[float]) -> None:
        self.values = sorted(set(self.values) | {round(abs(float(v)), 9) for v in values if v is not None})

    def has(self, number: float, half_unit: float, tolerance: float) -> bool:
        import bisect

        target = abs(number)
        window = max(tolerance * target / (1 - tolerance) if tolerance < 1 else target, half_unit, 1e-9)
        lo = bisect.bisect_left(self.values, target - window)
        hi = bisect.bisect_right(self.values, target + window)
        return any(_close(number, c, half_unit, tolerance) for c in self.values[lo:hi])


class Verifier:
    def __init__(self, spec: ReportSpec, rows: list[dict], columns: list[str], *, truncated: bool = False,
                 plotted: dict | None = None, requirement: Requirement | None = None, context_text: str = "",
                 tolerance: float = 0.005) -> None:
        self.spec = spec
        self.rows = rows
        self.columns = columns
        self.truncated = truncated
        self.plotted = plotted or {}
        self.requirement = requirement
        self.context_text = context_text
        self.tolerance = tolerance
        self.profile: DatasetProfile = profile(rows, columns, truncated=truncated, label_column=spec.chart.x)
        self.checks: list[VerificationCheck] = []
        self._build_value_sets()

    # ------------------------------------------------------------------ value sets
    def _numeric_columns(self, include_ids: bool = True) -> list[str]:
        return self.profile.numeric_columns(include_ids=include_ids)

    def _build_value_sets(self) -> None:
        rows, numeric = self.rows, self._numeric_columns()
        self.cells = _Values(row[c] for row in rows for c in numeric if is_number(row.get(c)))
        plotted = [v for series in self.plotted.values() for key, values in series.items() if key != "x"
                   for v in values if v is not None]
        self.cells.add(plotted)

        derived: list[float] = [len(rows)]
        percents: list[float] = []
        for column in numeric:
            values = [float(row[column]) for row in rows if is_number(row.get(column))]
            if not values:
                continue
            total = sum(values)
            derived += [total, total / len(values), min(values), max(values), len(values)]
            ordered = sorted(values, reverse=True)
            if len(ordered) > 1:
                derived.append(ordered[0] - ordered[1])
                derived.append(values[-1] - values[0])
                percents.append(_pct(values[0], values[-1]))
            for a, b in zip(values, values[1:]):
                derived.append(b - a)
                percents.append(_pct(a, b))
            if total and not is_identifier(column):
                percents += [v / total * 100 for v in values]
            percents += values + [v * 100 for v in values if abs(v) <= 1]  # columns that already hold rates
        for series in self.plotted.values():
            for key, values in series.items():
                clean = [v for v in values if v is not None] if key != "x" else []
                if clean and sum(clean):
                    derived.append(sum(clean))
                    percents += [v / sum(clean) * 100 for v in clean]
        for column in self.columns:
            derived.append(self.profile.stats[column].distinct)
        for row in rows:  # date parts of date values
            for value in row.values():
                if isinstance(value, str) and ISO_DATE.match(value):
                    derived += [int(value[:4]), int(value[5:7]), int(value[8:10])]
        context = [n.value for n in extract_numbers(self.context_text)]
        for iso in ISO_IN_TEXT.findall(self.context_text):  # "2024-12-31" in the request allows 2024, 12, 31
            context += [int(iso[:4]), int(iso[5:7]), int(iso[8:10])]
        if self.requirement is not None:
            req = self.requirement
            context += [n.value for n in extract_numbers(" ".join(
                [req.title, req.intent, *(f.value for f in req.filters), *(req.clarifications.values()),
                 req.time_scope.description if req.time_scope else ""]))]
            if req.limit:
                context.append(req.limit)
        derived += context
        # counts: rows per category value ("8 UHNW customers"); identifiers are unique, so not counted
        for column in self.columns:
            if self.profile.stats[column].kind in ("text", "date") and not is_identifier(column):
                derived += value_counts(rows, column).values()
        for sums in self.profile.subtotals.values():  # e.g. NNA per product type across risk levels
            derived += sums.values()
        self.derived = _Values(derived)
        self.percents = _Values(p for p in percents if p is not None)

    def _known(self, number: Number) -> bool:
        if number.percent:
            return self.percents.has(number.value, number.half_unit, self.tolerance)
        return (self.cells.has(number.value, number.half_unit, self.tolerance)
                or self.derived.has(number.value, number.half_unit, self.tolerance))

    # ------------------------------------------------------------------ helpers
    def check(self, name: str, passed: bool, detail: str = "", expected: Any = None, actual: Any = None) -> None:
        self.checks.append(VerificationCheck(name=name, passed=passed, detail=detail, expected=expected, actual=actual))

    def texts(self) -> list[tuple[str, str]]:
        items = [("title", self.spec.title), ("summary", self.spec.summary), ("chart title", self.spec.chart.title)]
        items += [(f"insight {i + 1}", insight.text) for i, insight in enumerate(self.spec.insights)]
        return [(where, text) for where, text in items if text]

    def label_columns(self) -> list[str]:
        chart = self.spec.chart
        candidates = [c for c in (chart.x, chart.series) if c]
        candidates += [c for c in self.columns if self.profile.stats[c].kind in ("text", "date")]
        if self.profile.label_column:
            candidates.append(self.profile.label_column)
        return [c for c in dict.fromkeys(candidates) if c in self.columns]

    def labels_for(self, column: str, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str) and ISO_DATE.match(value):
            return date_labels(value)
        labels = [label_key(value)]
        if is_number(value) and "month" in column.lower() and float(value).is_integer() and 1 <= value <= 12:
            labels += list(MONTH_NAMES[int(value)])
        return [label for label in labels if len(label) >= 2 or label.isdigit() and is_identifier(column)]

    def mentioned(self, sentence: str) -> dict[tuple[str, str], list[int]]:
        """{(column, key): row indexes} for entities named in the sentence."""
        found: dict[tuple[str, str], list[int]] = {}
        for column in self.label_columns():
            for index, row in enumerate(self.rows):
                for label in self.labels_for(column, row.get(column)):
                    if re.search(rf"(?<![\w-]){re.escape(label)}(?![\w-])", sentence, re.IGNORECASE):
                        found.setdefault((column, label_key(row.get(column))), []).append(index)
                        break
        return found

    # ------------------------------------------------------------------ checks
    def run(self) -> VerificationResult:
        self.check_dataset()
        self.check_columns_and_shape()
        self.check_chart_values()
        self.check_requirement()
        self.check_numbers()
        self.check_claims()
        issues = [f"{c.name}: {c.detail}" for c in self.checks if not c.passed]
        return VerificationResult(passed=not issues, checks=self.checks, issues=issues)

    def check_dataset(self) -> None:
        self.check("dataset_complete", not self.truncated,
                   "result was truncated at the row cap; totals and rankings would be incomplete - aggregate further"
                   if self.truncated else f"{len(self.rows)} row(s), not truncated")
        if not self.rows:
            n = len(self.spec.insights)
            self.check("empty_result", n == 0, f"{n} insight(s) written about an empty result" if n
                       else "empty result reported without insights")
        else:
            self.check("empty_result", True, "result has rows")

    def check_columns_and_shape(self) -> None:
        chart, columns = self.spec.chart, set(self.columns)
        wanted = [c for c in [chart.x, chart.series, *chart.y, *self.spec.table_columns] if c]
        missing = sorted({c for c in wanted if c not in columns})
        not_numeric = [y for y in chart.y if y in columns and self.rows and self.profile.stats[y].kind != "numeric"]
        problems = ([f"missing column(s) {missing}"] if missing else []) + \
                   ([f"y column(s) {not_numeric} are not numeric"] if not_numeric else [])
        self.check("columns_exist", not problems, "; ".join(problems) or "all referenced columns exist",
                   expected=self.columns, actual=wanted)

        shape: list[str] = []
        kind = chart.type
        if kind in ("bar", "grouped_bar", "line", "pie") and not chart.x:
            shape.append(f"{kind} chart needs an x column")
        if kind != "table" and not chart.y:
            shape.append(f"{kind} chart needs at least one y column")
        if kind in ("pie", "kpi") and len(chart.y) > 1:
            shape.append(f"{kind} chart takes exactly one y column")
        if kind == "grouped_bar" and not chart.series and len(chart.y) < 2:
            shape.append("grouped_bar needs a series column or several y columns")
        if kind == "kpi" and len(self.rows) > 1 and chart.aggregation == "none":
            shape.append(f"kpi shows one value but the result has {len(self.rows)} rows and no aggregation")
        if kind in ("bar", "grouped_bar", "line", "pie") and chart.aggregation == "none" and chart.x and not missing:
            keys = [(label_key(r.get(chart.series)) if chart.series else "", label_key(r.get(chart.x))) for r in self.rows]
            repeated = len(keys) - len(set(keys))
            if repeated:
                shape.append(f"x values repeat in {repeated} row(s) with aggregation 'none'; set an aggregation "
                             "or plot another column")
        if kind == "pie" and not missing:
            negatives = [v for s in self.plotted.values() for v in s.get(chart.y[0], []) if v is not None and v < 0]
            if negatives:
                shape.append("pie chart cannot show negative values")
        self.check("chart_shape", not shape, "; ".join(shape) or f"{kind} chart fits the data")

    def check_chart_values(self) -> None:
        chart = self.spec.chart
        if chart.type == "table":
            self.check("chart_values", True, "table only; nothing plotted")
            return
        if any(not c.passed for c in self.checks if c.name == "columns_exist"):
            self.check("chart_values", False, "not recomputed: referenced columns are missing")
            return
        expected = _recompute(chart, self.rows)
        mismatches: list[str] = []
        for series, values in expected.items():
            drawn = self.plotted.get(series)
            if drawn is None:
                mismatches.append(f"series '{series or chart.y}' missing from the chart")
                continue
            if list(drawn.get("x", [])) != list(values["x"]):
                mismatches.append(f"x categories differ for series '{series}'")
                continue
            for y in chart.y:
                for x, want, got in zip(values["x"], values[y], drawn.get(y, [])):
                    if (want is None) != (got is None) or (want is not None and abs(want - got) > 1e-6 * max(1, abs(want))):
                        mismatches.append(f"{y} at {x or 'value'}: plotted {got}, data gives {want}")
        extra = set(self.plotted) - set(expected)
        if extra:
            mismatches.append(f"chart has series not in the data: {sorted(extra)}")
        self.check("chart_values", not mismatches, "; ".join(mismatches[:5]) or "plotted values match the data")

    def check_requirement(self) -> None:
        req = self.requirement
        if req is not None and req.limit and not self.truncated:
            self.check("row_limit", len(self.rows) <= req.limit, f"{len(self.rows)} rows for a limit of {req.limit}",
                       expected=req.limit, actual=len(self.rows))
        if req is None or not req.sort or len(self.rows) < 2:
            return
        for sort in req.sort[:1]:
            column = _match_column(sort.by, self.columns, self._numeric_columns(include_ids=False))
            if column is None:
                self.check("ordering", True, f"not checked: no result column matches '{sort.by}'")
                continue
            values = [row.get(column) for row in self.rows if row.get(column) is not None]
            pairs = list(zip(values, values[1:]))
            descending = sort.direction == "desc"
            ok = all((a >= b) if descending else (a <= b) for a, b in pairs) if all(
                type(a) is type(b) or (is_number(a) and is_number(b)) for a, b in pairs) else True
            self.check("ordering", ok, f"rows {'are' if ok else 'are not'} sorted by {column} {sort.direction}")

    def check_numbers(self) -> None:
        untraceable = [f"'{n.text}' in {where}" for where, text in self.texts()
                       for n in extract_numbers(text) if not self._known(n)]
        self.check("numbers_traceable", not untraceable,
                   ("number(s) not found in the data: " + ", ".join(untraceable[:8])) if untraceable
                   else "every number in the text matches the data")
        bad = []
        for i, insight in enumerate(self.spec.insights):
            for value in insight.claimed_values:
                if isinstance(value, str):
                    numbers = extract_numbers(value)
                else:
                    numbers = [Number(str(value), float(value), 1e-9, False)]
                for n in numbers:
                    if not (self._known(n) or self.percents.has(n.value, n.half_unit, self.tolerance)):
                        bad.append(f"{value} (insight {i + 1})")
        self.check("claimed_values", not bad, ("claimed value(s) not found in the data: " + ", ".join(bad[:8])) if bad
                   else "every claimed value matches the data")

    def check_claims(self) -> None:
        ranking: list[str] = []
        attribution: list[str] = []
        measures = [y for y in self.spec.chart.y if y in self.columns and self.profile.stats[y].kind == "numeric"] \
            or self._numeric_columns(include_ids=False)
        for where, text in self.texts():
            for sentence in SENTENCE.split(text):
                entities = self.mentioned(sentence)
                if len(entities) != 1:
                    continue
                (column, key), indexes = next(iter(entities.items()))
                is_max, is_min = bool(MAX_WORDS.search(sentence)), bool(MIN_WORDS.search(sentence))
                if (is_max != is_min) and not NOT_FIRST.search(sentence) and measures:
                    magnitude = bool(NEGATIVE_CONTEXT.search(sentence))
                    leaders = {m: self._extreme(column, m, highest=is_max, magnitude=magnitude) for m in measures}
                    if not any(key in names for names in leaders.values()):
                        word = "highest" if is_max else "lowest"
                        best = ", ".join(f"{m}: {', '.join(sorted(n)) or '-'}" for m, n in leaders.items())
                        ranking.append(f"{where} says {key} is the {word}, but the data gives {best}")
                own = _Values([self.rows[i][c] for i in indexes for c in self._numeric_columns() if is_number(self.rows[i].get(c))])
                own.add(v for s in self.plotted.values() for y, vals in s.items() if y != "x"
                        for x, v in zip(s["x"], vals) if x == key and v is not None)
                for number in extract_numbers(sentence):
                    if number.percent or own.has(number.value, number.half_unit, self.tolerance):
                        continue
                    if self.derived.has(number.value, number.half_unit, self.tolerance):
                        continue
                    if self.cells.has(number.value, number.half_unit, self.tolerance):
                        attribution.append(f"{where}: '{number.text}' is attributed to {key} but belongs to another row")
        self.check("ranking_claims", not ranking, "; ".join(ranking[:5]) or "ranking statements name the right entity")
        self.check("entity_values", not attribution, "; ".join(attribution[:5]) or "values are attributed to the right entity")

    def _extreme(self, column: str, measure: str, *, highest: bool, magnitude: bool = False) -> set[str]:
        totals: dict[str, float] = {}
        chart = self.spec.chart
        if chart.aggregation != "none" and column == chart.x and self.plotted:
            for series in self.plotted.values():
                for x, value in zip(series["x"], series.get(measure, [])):
                    if value is not None:
                        totals[x] = totals.get(x, 0.0) + value
        else:
            for row in self.rows:
                value = row.get(measure)
                if is_number(value):
                    key = label_key(row.get(column))
                    totals[key] = max(totals.get(key, value), value) if highest else min(totals.get(key, value), value)
        leaders = self._pick(totals, highest, magnitude)
        subtotals = self.profile.subtotals.get((column, measure))
        if subtotals:  # "Fund is the lowest" may mean Fund's subtotal across the other category
            leaders |= self._pick(subtotals, highest, magnitude)
        return leaders

    @staticmethod
    def _pick(totals: dict[str, float], highest: bool, magnitude: bool) -> set[str]:
        if not totals:
            return set()
        if magnitude:
            totals = {k: abs(v) for k, v in totals.items()}
        target = max(totals.values()) if highest else min(totals.values())
        return {k for k, v in totals.items() if abs(v - target) <= 1e-9 * max(1, abs(target))}


def _pct(a: float, b: float) -> float | None:
    return (b - a) / abs(a) * 100 if a else None


def _match_column(term: str, columns: list[str], preferred: list[str]) -> str | None:
    words = {w for w in re.split(r"[^a-z0-9]+", term.lower()) if w}
    scored = []
    for column in columns:
        parts = set(column.lower().split("_"))
        overlap = len(words & parts)
        if overlap or column.lower() == term.lower():
            scored.append((overlap + (column in preferred), column))
    return max(scored)[1] if scored else None


def _recompute(chart, rows: list[dict]) -> dict[str, dict[str, list]]:
    """Independent recomputation of the plotted values with pandas (not the chart code)."""
    import pandas as pd

    if not rows:
        return {}
    frame = pd.DataFrame(rows)
    frame["_x"] = frame[chart.x].map(label_key) if chart.x else ""
    frame["_s"] = frame[chart.series].map(label_key) if chart.series else ""
    for y in chart.y:
        frame[y] = pd.to_numeric(frame[y], errors="coerce")
    out: dict[str, dict[str, list]] = {}
    for series, part in frame.groupby("_s", sort=False):
        if chart.aggregation == "none":
            data = {"x": list(part["_x"])}
            for y in chart.y:
                data[y] = [None if pd.isna(v) else float(v) for v in part[y]]
        else:
            grouped = part.groupby("_x", sort=False)
            data = {"x": list(dict.fromkeys(part["_x"]))}
            for y in chart.y:
                how = {"sum": lambda s: s.sum(min_count=1), "avg": "mean", "min": "min", "max": "max",
                       "count": "count"}[chart.aggregation]
                series_values = grouped[y].agg(how)
                data[y] = [None if pd.isna(series_values[x]) else float(series_values[x]) for x in data["x"]]
        out[str(series)] = data
    return out


def verify_report(spec: ReportSpec, rows: list[dict], columns: list[str], **kwargs: Any) -> VerificationResult:
    return Verifier(spec, rows, columns, **kwargs).run()
