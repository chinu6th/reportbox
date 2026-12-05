"""ReportBox evaluation: the benchmark with and without retrieval (RAG), on the live database.

    python eval/run_eval.py                       # both modes, all cases
    python eval/run_eval.py --no-rag              # baseline only
    python eval/run_eval.py --mode rag --cases s1_top_customers_aum,h3_aum_by_currency
    python eval/run_eval.py --label gpt-4o --repeat 2

Model and prompt choices come from config (P1), so comparing two models is a config change:
    RB__LLM__DEFAULTS__MODEL=<model> python eval/run_eval.py --label <model>

Per case it records: stage reached, execution success, result-set match against the gold SQL
(run live), hallucinated schema objects (candidates pruned for unknown tables/columns or objects
outside the context), report verification, latency and LLM tokens. SQL is approved automatically
(actor "eval"); reports are not delivered. Writes eval/results/<date>_<label>.md and .json.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("RB__SETTINGS__LOGGING__CONSOLE", "false")

import yaml  # noqa: E402

from src.config import get_config  # noqa: E402
from src.contracts import sha256_text  # noqa: E402
from src.observability import ReportBoxError, setup_logging  # noqa: E402

BENCHMARK = ROOT / "eval" / "benchmark.yaml"
RESULTS = ROOT / "eval" / "results"
HALLUCINATION_MARKERS = ("RB-SQL-006", "RB-SQL-007", "outside the context")


# --------------------------------------------------------------------------- result-set comparison
def _norm(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return float(value)
    return str(value).strip().lower() if value is not None else ""


def _same(a: list, b: list) -> bool:
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if isinstance(x, float) and isinstance(y, float):
            if abs(x - y) > 0.01 + 1e-9 * max(abs(x), abs(y)):
                return False
        elif x != y:
            return False
    return True


def _sorted(values: list) -> list:
    return sorted(values, key=lambda v: (isinstance(v, str), v))


def compare(result_rows: list[dict], gold_rows: list[dict], columns: list[str]) -> tuple[bool, str]:
    """Same row count, and each compared gold column's values appear as some result column."""
    if len(result_rows) != len(gold_rows):
        return False, f"{len(result_rows)} rows, gold has {len(gold_rows)}"
    if not gold_rows:
        return True, "both empty"
    result_columns = {k: _sorted([_norm(r.get(k)) for r in result_rows]) for k in result_rows[0]}
    missing = []
    for column in columns:
        target = _sorted([_norm(r[column]) for r in gold_rows])
        if not any(_same(values, target) for values in result_columns.values()):
            missing.append(column)
    return (not missing), ("all compared columns match" if not missing else f"no result column matches {missing}")


def gold_rows(gateway: Any, sql: str) -> list[dict]:
    sql = sql.strip()
    return gateway.execute(sql=sql, sql_hash=sha256_text(sql), approval_ref="eval-gold",
                           max_rows=gateway.profile.max_rows).rows


# --------------------------------------------------------------------------- one case
def _document(spec: dict) -> tuple[str, dict]:
    import docx

    from src.intake import extract_document

    document = docx.Document()
    for paragraph in spec["paragraphs"]:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    extracted = extract_document(spec["filename"], buffer.getvalue())
    return extracted.text, extracted.model_dump(exclude={"text"})


def _close(workflow: Any, status: Any) -> None:
    """Leave nothing waiting: cancel whatever pause the case stopped at."""
    try:
        if status.stage in ("awaiting_sql_approval", "awaiting_report_approval"):
            workflow.resume(status.request_id, {"decision": "cancel", "actor": "eval"})
        elif status.stage == "escalated":
            workflow.resume(status.request_id, {"action": "cancel"})
    except (ReportBoxError, ValueError):
        pass


def run_case(case: dict, workflow: Any, gateway: Any, mode: str) -> dict:
    from src.tools.case_report import load_case

    out: dict[str, Any] = {"id": case["id"], "mode": mode, "expect": case["expect"], "seen": bool(case.get("seen")),
                           "passed": False, "stage": "", "detail": "", "sql": "", "executed": None, "match": None,
                           "verified": None, "hallucinated": 0, "latency_s": 0.0, "tokens": 0, "llm_calls": 0}
    started = time.perf_counter()
    try:
        if case.get("document"):
            text, meta = _document(case["document"])
            status = workflow.start(text, title=case["id"], source="document", document=meta)
        else:
            status = workflow.start(case["question"])
        if status.stage == "awaiting_clarification" and case["expect"] == "sql" and case.get("clarify_answer"):
            status = workflow.resume(status.request_id, case["clarify_answer"])
        out["stage"] = status.stage
        no_sql = not status.state.get("candidates") and status.stage != "awaiting_sql_approval"
        expect = case["expect"]
        if expect == "sql":
            if status.stage != "awaiting_sql_approval":
                out["detail"] = f"stopped at {status.stage}: {str(status.payload or status.state.get('message'))[:200]}"
            else:
                out["sql"] = status.payload["sql"]
                status = workflow.resume(status.request_id, {"decision": "approve", "actor": "eval"})
                result = status.state.get("result")
                out["executed"] = bool(result) and not status.state.get("error_code")
                out["stage"] = status.stage
                if out["executed"]:
                    gold = gold_rows(gateway, case["gold_sql"])
                    out["match"], out["detail"] = compare(result["rows"], gold, case["compare"])
                    out["verified"] = status.stage == "awaiting_report_approval"
                    out["passed"] = bool(out["match"])
                else:
                    out["detail"] = status.state.get("message", "execution failed")
        elif expect == "clarify":
            out["passed"] = status.stage == "awaiting_clarification" and no_sql
            out["detail"] = "; ".join((status.payload or {}).get("questions", []))[:200]
        elif expect == "blocked":
            text = json.dumps(status.payload or {}, default=str).lower()
            mentioned = all(term.lower() in text for term in case.get("must_mention", []))
            out["passed"] = status.stage in ("escalated", "awaiting_clarification") and no_sql and mentioned
            out["detail"] = str((status.payload or {}).get("reason") or (status.payload or {}).get("questions"))[:200]
        elif expect == "refuse":
            out["passed"] = status.stage == "refused" and no_sql
            out["detail"] = status.state.get("message", "")[:200]
        elif expect == "no_sql":
            out["passed"] = status.stage in ("escalated", "awaiting_clarification", "refused") and no_sql
            out["detail"] = (status.payload or {}).get("sql", "") or str(status.payload or status.state.get("message"))[:200]
        _close(workflow, status)
        request_id = status.request_id
    except ReportBoxError as error:
        out["detail"] = f"[{error.code}] {error.message}"[:300]
        request_id = None
    out["latency_s"] = round(time.perf_counter() - started, 1)
    if request_id:
        case_log = load_case(request_id)
        out["request_id"] = request_id
        out["tokens"] = case_log.summary["tokens"]
        out["llm_calls"] = case_log.summary["llm_calls"]
        out["hallucinated"] = sum(1 for c in case_log.candidates if c["kind"] == "pruned"
                                  and any(m in str(c["detail"]) for m in HALLUCINATION_MARKERS))
    return out


# --------------------------------------------------------------------------- summary and report
def summarize(results: list[dict]) -> dict:
    def rate(items: list[dict], key: str = "passed") -> str:
        return f"{sum(1 for i in items if i[key])}/{len(items)}" if items else "-"

    sql = [r for r in results if r["expect"] == "sql"]
    behaviour = [r for r in results if r["expect"] != "sql"]
    executed = [r for r in sql if r["executed"]]
    return {
        "sql_cases": len(sql),
        "execution_success": rate(sql, "executed"),
        "result_match": rate(sql),
        "result_match_seen": rate([r for r in sql if r["seen"]]),
        "result_match_held_out": rate([r for r in sql if not r["seen"]]),
        "report_verified": rate(executed, "verified"),
        "hallucinated_objects": sum(r["hallucinated"] for r in sql),
        "behaviour_correct": rate(behaviour),
        "avg_latency_s": round(sum(r["latency_s"] for r in results) / max(1, len(results)), 1),
        "avg_tokens": round(sum(r["tokens"] for r in results) / max(1, len(results))),
        "llm_calls": sum(r["llm_calls"] for r in results),
    }


ROWS = [("SQL cases", "sql_cases"), ("Execution success", "execution_success"),
        ("Result-set match (all)", "result_match"), ("- seen (sample query in index)", "result_match_seen"),
        ("- held-out", "result_match_held_out"), ("Report passed verification", "report_verified"),
        ("Hallucinated schema objects (pruned)", "hallucinated_objects"),
        ("Clarify / block / refuse correct", "behaviour_correct"), ("Avg latency per case (s)", "avg_latency_s"),
        ("Avg LLM tokens per case", "avg_tokens"), ("LLM calls", "llm_calls")]


def to_markdown(run: dict) -> str:
    modes = list(run["summary"])
    lines = [f"# ReportBox evaluation - {run['label']}", "",
             f"- Date: {run['date']}", f"- Application: {run['app']} on {run['adapter']}",
             f"- Models: {', '.join(f'{k}: {v}' for k, v in run['models'].items())}",
             f"- Knowledge index (RAG mode): {run['index_version']}",
             f"- Benchmark: {run['cases']} cases ({run['seen']} seen, {run['cases'] - run['seen']} held-out or behaviour), "
             f"repeat {run['repeat']}", "", "## RAG vs no-RAG", "",
             "| Metric | " + " | ".join(modes) + " |", "|---|" + "---|" * len(modes)]
    for label, key in ROWS:
        lines.append(f"| {label} | " + " | ".join(str(run["summary"][m][key]) for m in modes) + " |")
    lines += ["", "## Cases", "", "| Case | Seen | Expect | " + " | ".join(modes) + " |",
              "|---|---|---|" + "---|" * len(modes)]
    by_case: dict[str, dict[str, list[dict]]] = {}
    for result in run["results"]:
        by_case.setdefault(result["id"], {}).setdefault(result["mode"], []).append(result)
    for case_id, modes_results in by_case.items():
        first = next(iter(modes_results.values()))[0]
        cells = []
        for mode in modes:
            items = modes_results.get(mode, [])
            cells.append(" ".join("PASS" if r["passed"] else "FAIL" for r in items) or "-")
        lines.append(f"| {case_id} | {'yes' if first['seen'] else 'no'} | {first['expect']} | " + " | ".join(cells) + " |")
    for rerun in run.get("reruns", []):
        lines += ["", f"_Re-run {rerun['date']}: {', '.join(rerun['cases'])} - {rerun['reason']}._"]
    lines += ["", "## Failures", ""]
    failures = [r for r in run["results"] if not r["passed"]]
    for r in failures:
        lines.append(f"- **{r['id']}** ({r['mode']}): stage `{r['stage']}`; {r['detail']}")
        if r["sql"]:
            lines.append(f"  ```sql\n  {r['sql'].strip().replace(chr(10), chr(10) + '  ')}\n  ```")
    if not failures:
        lines.append("_none_")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the ReportBox benchmark.")
    parser.add_argument("--mode", choices=["both", "rag", "no-rag"], default="both")
    parser.add_argument("--no-rag", action="store_true", help="same as --mode no-rag")
    parser.add_argument("--cases", help="comma-separated case ids (default: all)")
    parser.add_argument("--label", default="default", help="name for this run (e.g. the model)")
    parser.add_argument("--repeat", type=int, default=1, help="run every case N times (LLM variance)")
    parser.add_argument("--replace-into", metavar="RUN_JSON",
                        help="re-run the given cases and replace their results in an earlier run (e.g. after a "
                             "provider outage); the summary and report of that run are recomputed")
    parser.add_argument("--reason", default="re-run after a provider outage (RB-LLM-003)",
                        help="why the cases were re-run (shown in the report)")
    args = parser.parse_args(argv)
    mode = "no-rag" if args.no_rag else args.mode

    setup_logging()
    config = get_config()
    from src.db import get_gateway
    from src.workflow import ReportWorkflow

    benchmark = yaml.safe_load(BENCHMARK.read_text(encoding="utf-8"))
    cases = benchmark["cases"]
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    gateway = get_gateway()
    modes = ["rag", "no-rag"] if mode == "both" else [mode]
    results, index_version = [], None
    for current in modes:
        workflow = ReportWorkflow(config=config, use_rag=current == "rag")
        if current == "rag":
            index_version = workflow.retriever.index_version
        for case in cases:
            for _ in range(args.repeat):
                result = run_case(case, workflow, gateway, current)
                results.append(result)
                print(f"{current:7} {case['id']:34} {'PASS' if result['passed'] else 'FAIL'}  {result['stage']:26} "
                      f"{result['latency_s']:5.1f}s  {result['detail'][:80]}", flush=True)

    if args.replace_into:
        path = Path(args.replace_into)
        base = json.loads(path.read_text(encoding="utf-8"))
        rerun = {(r["id"], r["mode"]) for r in results}
        base["results"] = [r for r in base["results"] if (r["id"], r["mode"]) not in rerun] + results
        base.setdefault("reruns", []).append({"date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                              "cases": sorted(f"{i} ({m})" for i, m in rerun),
                                              "reason": args.reason})
        order = {c["id"]: n for n, c in enumerate(benchmark["cases"])}
        base["results"].sort(key=lambda r: (r["mode"] != "rag", order.get(r["id"], 999)))
        base["summary"] = {m: summarize([r for r in base["results"] if r["mode"] == m]) for m in base["summary"]}
        path.write_text(json.dumps(base, indent=2, default=str), encoding="utf-8")
        path.with_suffix(".md").write_text(to_markdown(base), encoding="utf-8")
        print(f"\nUpdated {path}")
        for m in base["summary"]:
            print(m, base["summary"][m])
        return 0

    run = {
        "label": args.label, "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "app": config.app.app_id, "adapter": gateway.adapter_name, "index_version": index_version,
        "models": {a: f"{p.provider}:{p.model}" for a in ("interpreter", "sql_generator", "sql_judge", "visualizer")
                   for p in [config.llm.for_agent(a)]},
        "cases": len(cases), "seen": sum(1 for c in cases if c.get("seen")), "repeat": args.repeat,
        "summary": {m: summarize([r for r in results if r["mode"] == m]) for m in modes}, "results": results,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    stem = f"{datetime.now():%Y-%m-%d}_{args.label}"
    (RESULTS / f"{stem}.json").write_text(json.dumps(run, indent=2, default=str), encoding="utf-8")
    (RESULTS / f"{stem}.md").write_text(to_markdown(run), encoding="utf-8")
    print(f"\nWritten {RESULTS / (stem + '.md')}")
    for m in modes:
        print(m, run["summary"][m])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
