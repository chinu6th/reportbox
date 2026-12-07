"""Case report: the full story of one request, from its log and audit lines (P5).

    python -m src.tools.case_report RB-20261129-101227-047532 [--out case.md]
    python -m src.tools.case_report --list

Sections: summary, versions (prompts, models, index, adapter), step timeline with durations,
evidence, Tree-of-Thought candidates with scores and prune reasons, validation findings,
approvals (who, when, hash), execution, verification, delivery and freeze, LLM calls, errors.
The Studio's Case log page renders the same data.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import get_config

REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
STEP_EVENTS = ("step.started", "step.completed", "step.failed")
CONFIDENCE_COLUMNS = ["time", "candidate_id", "intent", "metadata", "sql", "basis"]


@dataclass
class Case:
    request_id: str
    lines: list[dict]
    audit: list[dict]
    summary: dict = field(default_factory=dict)
    versions: dict = field(default_factory=dict)
    steps: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    validation: list[dict] = field(default_factory=list)
    confidence: list[dict] = field(default_factory=list)
    approvals: list[dict] = field(default_factory=list)
    executions: list[dict] = field(default_factory=list)
    verification: list[dict] = field(default_factory=list)
    delivery: list[dict] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _ts(line: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(line["ts"])
    except (KeyError, ValueError):
        return None


def list_requests(config: Any = None, limit: int = 200) -> list[dict]:
    """Most recent first: [{request_id, modified, lines}]."""
    config = config or get_config()
    directory = config.path(config.settings.paths.logs_dir) / "requests"
    files = sorted(directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [{"request_id": f.stem, "modified": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
             "lines": sum(1 for _ in f.open(encoding="utf-8"))} for f in files]


def load_case(request_id: str, config: Any = None) -> Case:
    if not REQUEST_ID.match(request_id or ""):
        raise ValueError(f"Not a request id: {request_id!r}")
    config = config or get_config()
    lines = _read_jsonl(config.path(config.settings.paths.logs_dir) / "requests" / f"{request_id}.jsonl")
    audit = [a for a in _read_jsonl(config.path(config.settings.paths.audit_dir) / "audit.jsonl")
             if a.get("request_id") == request_id]
    case = Case(request_id, lines, audit)
    _build(case)
    return case


def _build(case: Case) -> None:
    lines = case.lines
    received = next((x for x in lines if x.get("event") == "request.received"), {})
    case.versions = {k: received.get(k) for k in ("environment", "adapter", "index_version", "prompt_versions",
                                                     "llm_profiles") if received.get(k) is not None}
    if not case.versions:  # PROD runs: versions live on the frozen definition
        started = next((x for x in lines if x.get("event") == "prod.run.started"), {})
        case.versions = {k: started.get(k) for k in ("environment", "report_id") if started.get(k)}

    open_steps: dict[str, dict] = {}
    for line in lines:
        event = line.get("event")
        if event == "step.started":
            open_steps[line.get("step")] = line
        elif event in ("step.completed", "step.failed"):
            case.steps.append({"time": line["ts"][11:23], "step": line.get("step"), "agent": line.get("agent"),
                               "outcome": "paused" if line.get("paused") else line.get("outcome"),
                               "duration_ms": line.get("duration_ms"), "error_code": line.get("error_code"),
                               "message": line.get("message", "")})
            open_steps.pop(line.get("step"), None)
        elif event == "rag.retrieved":
            for source, score in line.get("evidence") or []:
                case.evidence.append({"step": line.get("step"), "source_id": source, "score": score,
                                      "index_version": line.get("index_version")})
        elif event == "tot.mapping_generated":
            case.candidates.append({"candidate_id": line.get("candidate_id"), "kind": "mapping", "score": None,
                                    "detail": json.dumps(line.get("terms"), default=str)[:300]})
        elif event == "tot.candidate_scored":
            case.candidates.append({"candidate_id": line.get("candidate_id"), "kind": "scored",
                                    "score": line.get("score"), "detail": json.dumps(line.get("parts"), default=str)})
        elif event == "tot.candidate_pruned":
            case.candidates.append({"candidate_id": line.get("candidate_id"), "kind": "pruned", "score": None,
                                    "detail": line.get("reason") or line.get("message", "")})
        elif event == "sql.candidates_generated":
            case.candidates.append({"candidate_id": line.get("candidate_id"), "kind": "selected",
                                    "score": line.get("score"), "detail": line.get("message", "")})
        elif event == "tot.escalated":
            case.candidates.append({"candidate_id": "-", "kind": "escalated", "score": None,
                                    "detail": line.get("message", "")})
        elif event == "sql.confidence":
            scores = line.get("confidence") or {}
            row = {"time": line["ts"][11:23], "candidate_id": line.get("candidate_id")}
            for key in ("intent", "metadata", "sql"):
                item = scores.get(key) or {}
                row[key] = "-" if item.get("score") is None else f"{item['score']:.0%} {item.get('level', '')}"
            row["basis"] = " | ".join((scores.get(k) or {}).get("basis", "") for k in ("intent", "metadata", "sql"))
            case.confidence.append(row)
        elif event in ("sql.validated", "sql.rejected"):
            case.validation.append({"time": line["ts"][11:23], "event": event, "sql_hash": line.get("sql_hash"),
                                    "codes": line.get("reason_codes") or [], "message": line.get("message", "")})
        elif event in ("db.executed", "db.failed", "db.explained"):
            case.executions.append({"time": line["ts"][11:23], "event": event, "rows": line.get("row_count"),
                                    "duration_ms": line.get("duration_ms"), "approval_ref": line.get("approval_ref"),
                                    "message": line.get("message", "")})
        elif event in ("verifier.passed", "verifier.failed"):
            case.verification.append({"time": line["ts"][11:23], "event": event,
                                      "failed_checks": line.get("failed_checks") or [],
                                      "message": line.get("message", "")})
        elif event in ("delivery.exported", "report.frozen", "prod.run.completed"):
            case.delivery.append({"time": line["ts"][11:23], "event": event, "message": line.get("message", ""),
                                  "files": line.get("files") or ([line["path"]] if line.get("path") else [])})
        elif event == "llm.call.completed":
            case.llm_calls.append({"step": line.get("step"), "agent": line.get("agent"),
                                   "prompt": f"{line.get('prompt_id') or 'embedding'}@{line.get('prompt_version') or '-'}",
                                   "model": f"{line.get('provider')}:{line.get('model')}",
                                   "duration_ms": line.get("duration_ms"), "tokens_in": line.get("tokens_in") or 0,
                                   "tokens_out": line.get("tokens_out") or 0})
        if line.get("error_code") and line.get("outcome") in ("fail", "warn"):
            case.errors.append({"time": line["ts"][11:23], "event": event, "error_code": line["error_code"],
                                "message": line.get("message", "")})
    for step, line in open_steps.items():  # started but never finished (process stopped)
        case.steps.append({"time": line["ts"][11:23], "step": step, "agent": line.get("agent"),
                           "outcome": "unfinished", "duration_ms": None, "error_code": None, "message": ""})

    for entry in case.audit:
        if entry.get("event", "").startswith("approval.") or entry.get("event") in ("report.frozen", "report.activated"):
            case.approvals.append({"time": entry["ts"][:19].replace("T", " "), "event": entry["event"],
                                   "actor": entry.get("actor"), "decision": entry.get("decision", "approve"
                                   if entry["event"].endswith("granted") else ""),
                                   "hash": (entry.get("sql_hash") or entry.get("report_hash") or "")[:12],
                                   "comment": entry.get("comment", "")})

    stamps = [t for t in map(_ts, lines) if t]
    closed = [a for a in case.audit if a.get("event") == "request.closed"]
    final = closed[-1].get("outcome") if closed else ("delivered" if any(
        d["event"] == "delivery.exported" for d in case.delivery) else "open / waiting")
    case.summary = {
        "request_id": case.request_id,
        "request": received.get("message", ""),
        "source": received.get("source", ""),
        "started": stamps[0].isoformat(timespec="seconds") if stamps else "",
        "elapsed_s": round((stamps[-1] - stamps[0]).total_seconds(), 1) if len(stamps) > 1 else 0,
        "status": final,
        "steps": len(case.steps),
        "llm_calls": len(case.llm_calls),
        "tokens": sum(c["tokens_in"] + c["tokens_out"] for c in case.llm_calls),
        "errors": len(case.errors),
    }


def _table(rows: list[dict], columns: list[str]) -> str:
    if not rows:
        return "_none_\n"
    out = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for row in rows:
        cells = [str(row.get(c, "") if row.get(c) is not None else "").replace("|", "/").replace("\n", " ")[:160]
                 for c in columns]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def to_markdown(case: Case) -> str:
    s, v = case.summary, case.versions
    parts = [
        f"# Case {case.request_id}\n",
        f"- **Request:** {s['request']}\n- **Source:** {s['source']}\n- **Started:** {s['started']} "
        f"(elapsed {s['elapsed_s']} s)\n- **Status:** {s['status']}\n- **LLM calls:** {s['llm_calls']} "
        f"({s['tokens']} tokens)\n- **Errors:** {s['errors']}\n",
        "## Versions\n",
        f"- Environment: {v.get('environment', '-')}, adapter: {v.get('adapter', '-')}, "
        f"index: {v.get('index_version', '-')}\n",
        "- Prompts: " + ", ".join(f"{k} {x}" for k, x in (v.get("prompt_versions") or {}).items()) + "\n",
        "- Models: " + ", ".join(f"{k}: {x}" for k, x in (v.get("llm_profiles") or {}).items()) + "\n",
        "## Steps\n", _table(case.steps, ["time", "step", "agent", "outcome", "duration_ms", "error_code"]),
        "## Evidence\n", _table(case.evidence, ["step", "source_id", "score", "index_version"]),
        "## Tree-of-Thought candidates\n", _table(case.candidates, ["candidate_id", "kind", "score", "detail"]),
        "## Confidence\n", _table(case.confidence, CONFIDENCE_COLUMNS),
        "## Validation\n", _table(case.validation, ["time", "event", "sql_hash", "codes", "message"]),
        "## Approvals\n", _table(case.approvals, ["time", "event", "actor", "decision", "hash", "comment"]),
        "## Execution\n", _table(case.executions, ["time", "event", "rows", "duration_ms", "approval_ref"]),
        "## Verification\n", _table(case.verification, ["time", "event", "failed_checks", "message"]),
        "## Delivery and freeze\n", _table(case.delivery, ["time", "event", "message", "files"]),
        "## LLM calls\n", _table(case.llm_calls, ["step", "agent", "prompt", "model", "duration_ms", "tokens_in",
                                                  "tokens_out"]),
        "## Errors\n", _table(case.errors, ["time", "event", "error_code", "message"]),
    ]
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Case report for one ReportBox request.")
    parser.add_argument("request_id", nargs="?")
    parser.add_argument("--list", action="store_true", help="list recent request ids")
    parser.add_argument("--out", help="write Markdown to this file instead of printing")
    args = parser.parse_args(argv)
    if args.list or not args.request_id:
        for item in list_requests(limit=30):
            print(f"{item['request_id']}  {item['modified']}  {item['lines']} lines")
        return 0
    try:
        case = load_case(args.request_id)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    if not case.lines:
        print(f"No log found for {args.request_id}", file=sys.stderr)
        return 1
    text = to_markdown(case)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Written {args.out}")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
