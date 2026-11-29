"""Inspect the frozen-report catalog and switch active versions (rollback). Definitions are never edited.

    python -m src.tools.report_catalog list
    python -m src.tools.report_catalog activate top_customers_by_aum 1.0.0 --actor alice
"""
from __future__ import annotations

import argparse
import sys

from ..audit import audit_event
from ..config import get_config
from ..observability import Event, ReportBoxError, log_event, setup_logging
from ..reporting.catalog import activate, app_reports_dir, list_reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ReportBox frozen-report catalog.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    act = sub.add_parser("activate", help="make an existing version active (rollback or roll forward)")
    act.add_argument("report_id")
    act.add_argument("version")
    act.add_argument("--actor", required=True)
    args = parser.parse_args(argv)
    setup_logging()
    directory = app_reports_dir(get_config())
    try:
        if args.command == "list":
            for entry in list_reports(directory):
                print(f"{entry['report_id']}  active {entry['active']}  versions {entry['versions']}  {entry['title']}")
            return 0
        previous = activate(directory, args.report_id, args.version)
    except ReportBoxError as error:
        print(error, file=sys.stderr)
        return 1
    audit_event(Event.REPORT_ACTIVATED, actor=args.actor, report_id=args.report_id, version=args.version,
                previous=previous)
    log_event(Event.REPORT_ACTIVATED, f"{args.report_id}: {previous} -> {args.version}")
    print(f"{args.report_id}: active {previous} -> {args.version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
