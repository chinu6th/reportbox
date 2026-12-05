"""Deterministic narrative for frozen reports (PROD has no LLM).

The template is Jinja2 in a sandbox with StrictUndefined. Variables:
  row_count, params (dict), params_text, stats[column] -> total, mean, minimum, maximum, argmax, argmin, count
Filter ``num`` formats amounts (25,312,447.12). The rendered text goes through the
same verifier as authored reports, so every number in it must trace to the data.
"""
from __future__ import annotations

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from ..contracts import ChartSpec
from ..observability import ReportBoxError
from ..observability.errors import VERIFY_FAILED
from .dataset import fmt_number, is_number, profile

_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False, trim_blocks=True, lstrip_blocks=True)
_ENV.filters["num"] = fmt_number


def params_text(params: dict) -> str:
    return ", ".join(f"{k} = {fmt_number(v) if is_number(v) else v}" for k, v in params.items())


def template_title(title: str, parameters: list) -> str:
    """Freeze time: a parameter default written in the title becomes a placeholder ('{{ as_of }}')."""
    for spec in parameters:
        if spec.type in ("date", "string") and spec.default and str(spec.default) in title:
            title = title.replace(str(spec.default), "{{ " + spec.name + " }}")
    return title


def render_title(title: str, params: dict) -> str:
    try:
        return _ENV.from_string(title).render(**params)
    except TemplateError as error:
        raise ReportBoxError(VERIFY_FAILED, f"Title template failed: {error}") from None


def default_template(chart: ChartSpec, numeric_columns: list[str], label_column: str | None) -> str:
    measure = next((y for y in chart.y if y in numeric_columns), None) or (numeric_columns[:1] or [None])[0]
    text = "{{ row_count }} row(s){% if params %} for {{ params_text }}{% endif %}."
    if measure:
        m = f'stats["{measure}"]'
        text += f"\n{{% if row_count %}}\nSum of {measure}: {{{{ {m}.total | num }}}}."
        if label_column:
            text += (f"\nHighest {label_column}: {{{{ {m}.argmax }}}} with {{{{ {m}.maximum | num }}}}."
                     f"\nLowest {label_column}: {{{{ {m}.argmin }}}} with {{{{ {m}.minimum | num }}}}.")
        text += "\n{% endif %}"
    return text


def render(template: str, *, rows: list[dict], columns: list[str], params: dict, label_column: str | None) -> str:
    data = profile(rows, columns, label_column=label_column)
    stats = {name: {"total": s.total, "mean": s.mean, "minimum": s.minimum, "maximum": s.maximum,
                    "argmax": s.argmax, "argmin": s.argmin, "count": s.count} for name, s in data.stats.items()}
    try:
        text = _ENV.from_string(template).render(row_count=len(rows), params=params,
                                                 params_text=params_text(params), stats=stats)
    except TemplateError as error:
        raise ReportBoxError(VERIFY_FAILED, f"Narrative template failed: {error}") from None
    return " ".join(line.strip() for line in text.splitlines() if line.strip())
