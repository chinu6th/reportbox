"""Interactive command-line runner for the authoring workflow (until the UI is rebuilt in Phase 7).

    python -m src.workflow.cli "<your request, in your domain's words>"
    python -m src.workflow.cli --auto-approve "Monthly trend of <a measure> for 2024"

At each pause you answer clarifications, approve/edit/reject the SQL, approve/reject the verified
report, or rephrase/cancel. --auto-approve approves both the SQL and the report.
"""
from __future__ import annotations

import argparse
import json
import sys

from ..observability import ReportBoxError, setup_logging
from .graph import ReportWorkflow


def _show(status) -> None:
    payload = status.payload or {}
    print(f"\n=== {status.request_id} | {status.stage} ===")
    if status.stage == "awaiting_clarification":
        for question in payload.get("questions", []):
            print(f"  ? {question}")
    elif status.stage == "awaiting_sql_approval":
        print(payload["sql"])
        print(f"  score {payload.get('score')} {payload.get('soft_scores')}")
        print(f"  tables {payload.get('tables')}  pii {payload.get('pii_columns')}")
        if payload.get("pii_output_columns"):
            print(f"  result columns masked in the report ({payload.get('pii_masking')}): {payload['pii_output_columns']}")
        for assumption in payload.get("assumptions", []):
            print(f"  assumption: {assumption}")
        for alt in payload.get("alternatives", []):
            print(f"  alternative {alt['candidate_id']} (score {alt['score']})")
        if payload.get("note"):
            print(f"  NOTE: {payload['note']}")
    elif status.stage == "awaiting_report_approval":
        report = payload["report"]
        print(f"  {report['title']}")
        print(f"  {report['summary']}")
        for insight in report["insights"]:
            print(f"  - {insight['text']}")
        for index, chart in enumerate([report["chart"], *report.get("extra_charts", [])]):
            print(f"  chart {index + 1}: {chart['type']} x={chart['x']} y={chart['y']} ({chart['aggregation']})")
        print(f"  chart files: {', '.join(payload.get('chart_paths') or []) or '-'}")
        for check in payload["verification"]["checks"]:
            print(f"  [{'PASS' if check['passed'] else 'FAIL'}] {check['name']}: {check['detail']}")
        print(f"  {payload['row_count']} rows; masked: {payload.get('masked_columns') or 'none'}")
        if payload.get("note"):
            print(f"  NOTE: {payload['note']}")
    elif status.stage == "escalated":
        diagnosis = payload.get("diagnosis") or {}
        print(f"  {diagnosis.get('headline') or payload.get('reason')}")
        for name, value in (diagnosis.get("understood") or {}).items():
            print(f"  understood - {name}: {value}")
        for problem in diagnosis.get("problems") or []:
            print(f"  PROBLEM ({problem['who']}): {problem['problem']}")
            print(f"    change: {problem['fix']}")
        if diagnosis.get("suggestion"):
            print(f"  try: {diagnosis['suggestion']}")
    else:
        if not status.state.get("deliverables"):
            print(f"  {status.state.get('message', '')}")
        for item in status.state.get("deliverables") or []:
            print(f"  {item['format']}: {item['path']}")
        result = status.state.get("result")
        if result and not status.state.get("deliverables"):
            print(f"  columns: {result['columns']}")
            for row in result["rows"][:15]:
                print(f"  {json.dumps(row, default=str)}")


class _NoTerminal(Exception):
    pass


def ask(prompt: str) -> str:
    """Read an answer; stop cleanly when nobody can answer (no terminal / end of input)."""
    try:
        return input(prompt)
    except EOFError:
        raise _NoTerminal from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the ReportBox authoring workflow interactively.")
    parser.add_argument("request", help="business reporting request")
    parser.add_argument("--auto-approve", action="store_true", help="approve the SQL and the verified report without asking")
    args = parser.parse_args(argv)
    setup_logging()
    workflow = ReportWorkflow()
    try:
        status = workflow.start(args.request)
        while status.waiting:
            _show(status)
            if status.stage == "awaiting_clarification":
                response = ask("answer> ")
            elif status.stage == "awaiting_sql_approval":
                if args.auto_approve:
                    response = {"decision": "approve", "actor": "cli-auto"}
                else:
                    choice = ask("approve / edit / reject / choose <id> / cancel> ").strip()
                    if choice.startswith("edit"):
                        response = {"decision": "edit", "sql": ask("new SQL> ")}
                    elif choice.startswith("reject"):
                        response = {"decision": "reject", "comment": ask("why> ")}
                    elif choice.startswith("choose"):
                        response = {"decision": "choose", "candidate_id": choice.split()[-1]}
                    else:
                        response = {"decision": choice or "approve"}
            elif status.stage == "awaiting_report_approval":
                if args.auto_approve:
                    response = {"decision": "approve", "actor": "cli-auto"}
                else:
                    choice = ask("approve / reject / reject sql / cancel> ").strip().lower()
                    if choice.startswith("reject"):
                        target = "sql" if "sql" in choice else "report"
                        response = {"decision": "reject", "target": target, "comment": ask("why> ")}
                    else:
                        response = {"decision": choice or "approve"}
            else:
                text = ask("rephrased request (empty = cancel)> ").strip()
                response = {"action": "rephrase", "text": text} if text else {"action": "cancel"}
            status = workflow.resume(status.request_id, response)
        _show(status)
    except _NoTerminal:
        _show(status)
        print("\nStopped: the workflow is waiting for input and no terminal is attached.", file=sys.stderr)
        return 2
    except ReportBoxError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
