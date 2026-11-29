"""Freeze a delivered report into the catalog (DEV/UAT; needs the database, no LLM).

    python -m src.tools.freeze_report <request_id> --report-id top_customers_by_aum \
        --param as_of=date:2024-12-31 --param min_aum=number:10000000 --actor alice

Each --param names a literal of the approved SQL (its value becomes the default) that PROD users
may change. Freezing re-runs the SQL with the defaults and refuses unless it reproduces the
approved data exactly. See src/reporting/freeze.py.
"""
from __future__ import annotations

import argparse
import sys

from ..config import get_config
from ..observability import ReportBoxError, setup_logging
from ..reporting.catalog import app_reports_dir
from ..reporting.freeze import freeze_report, load_manifest, parse_parameter


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Freeze a delivered ReportBox report into the catalog.")
    parser.add_argument("request_id", help="request id of the delivered report")
    parser.add_argument("--report-id", required=True, help="catalog id, e.g. top_customers_by_aum")
    parser.add_argument("--param", action="append", default=[], metavar="NAME=TYPE:DEFAULT",
                        help="types: string, integer, number, date, boolean")
    parser.add_argument("--actor", required=True, help="who freezes (recorded in the audit)")
    parser.add_argument("--description", default="")
    parser.add_argument("--title", help="report title; may use parameters, e.g. 'Top customers as of {{ as_of }}'")
    parser.add_argument("--no-activate", action="store_true", help="add the version without making it active")
    args = parser.parse_args(argv)
    setup_logging()
    config = get_config()
    try:
        from ..db import get_gateway

        gateway = get_gateway()
        manifest = load_manifest(config.path(config.settings.paths.exports_dir), config.app.app_id, args.request_id)
        definition, path = freeze_report(
            manifest, report_id=args.report_id, parameters=[parse_parameter(p) for p in args.param],
            gateway=gateway, reports_dir=app_reports_dir(config), actor=args.actor, description=args.description,
            activate=not args.no_activate, masking=gateway.policy.pii_masking, title=args.title,
        )
    except ReportBoxError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Frozen {definition.report_id} v{definition.version}: {path}")
    print(f"  parameters: {[p.name for p in definition.parameters] or 'none'}")
    print(f"  sql_hash {definition.sql_hash[:12]} (approved {definition.approved_sql_hash[:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
