"""Create or update the read-only PostgreSQL login used by ReportBox.

What it does (idempotent; safe to re-run):
- role from the app profile (default pb_postgres -> reportbox_reader), LOGIN only:
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS
- role defaults: default_transaction_read_only=on, statement_timeout, lock_timeout,
  idle_in_transaction_session_timeout=60s, search_path=<first allowlisted schema>
- CONNECT on the database; USAGE on the allowlisted schemas;
  SELECT on exactly the listed tables (nothing else)
- password: taken from the variable named by password_env; if it is not set, a strong
  random password is generated and appended to .env

Usage (from the project root; runs as the admin profile):
    python sql/private_banking/setup_reader_role.py
    python sql/private_banking/setup_reader_role.py --print-sql      # show statements, change nothing
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402

from src.config import get_config  # noqa: E402

TABLES = [
    "dim_customer", "dim_account", "dim_product", "dim_date",
    "dim_relationship_manager", "fact_portfolio",
]


def ensure_password(env_name: str) -> str:
    value = os.getenv(env_name)
    if value:
        return value
    value = secrets.token_urlsafe(32)
    env_file = ROOT / ".env"
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    with env_file.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        handle.write(f"\n# Read-only database login for ReportBox (created by setup_reader_role.py)\n{env_name}={value}\n")
    os.environ[env_name] = value
    print(f"Generated a new password and saved it to .env as {env_name}")
    return value


def statements(role: str, password: str | None, database: str, schemas: list[str], profile) -> list[sql.Composable]:
    r = sql.Identifier(role)
    attrs = sql.SQL("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS")
    pw = sql.Literal(password) if password is not None else sql.Literal("<generated>")
    tables = sql.SQL(", ").join(sql.Identifier(schemas[0], t) for t in TABLES)
    return [
        sql.SQL(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {name}) "
            "THEN CREATE ROLE {role}; END IF; END $$"
        ).format(name=sql.Literal(role), role=r),
        sql.SQL("ALTER ROLE {} WITH {} PASSWORD {}").format(r, attrs, pw),
        sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(r),
        sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(r, sql.Literal(f"{profile.statement_timeout_ms}ms")),
        sql.SQL("ALTER ROLE {} SET lock_timeout = {}").format(r, sql.Literal(f"{profile.lock_timeout_ms}ms")),
        sql.SQL("ALTER ROLE {} SET idle_in_transaction_session_timeout = '60s'").format(r),
        sql.SQL("ALTER ROLE {} SET search_path = {}").format(r, sql.Identifier(schemas[0])),
        sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(sql.Identifier(database), r),
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), r),
        *[sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {} FROM {}").format(sql.Identifier(s), r) for s in schemas],
        *[sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(s), r) for s in schemas],
        sql.SQL("GRANT SELECT ON TABLE {} TO {}").format(tables, r),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--admin-profile", default="pb_postgres_admin")
    parser.add_argument("--reader-profile", default=None, help="default: the active app's database profile")
    parser.add_argument("--print-sql", action="store_true")
    args = parser.parse_args()

    config = get_config()
    admin = config.databases[args.admin_profile]
    reader = config.databases[args.reader_profile] if args.reader_profile else config.database()
    if admin.adapter != "postgresql" or reader.adapter != "postgresql":
        raise SystemExit("This script supports PostgreSQL profiles only")
    if reader.user == admin.user:
        raise SystemExit(f"Reader profile uses the admin user '{admin.user}'; set a dedicated user first")

    with psycopg.connect(host=admin.host, port=admin.port, dbname=admin.database, user=admin.user,
                         password=admin.password(), connect_timeout=10, autocommit=True) as conn:
        if args.print_sql:
            for statement in statements(reader.user, None, reader.database, reader.schemas, reader):
                print(statement.as_string(conn) + ";")
            return
        password = ensure_password(reader.password_env)
        for statement in statements(reader.user, password, reader.database, reader.schemas, reader):
            conn.execute(statement)
    print(f"Role {reader.user} is ready: SELECT on {len(TABLES)} tables in {reader.schemas[0]}, read-only defaults set.")


if __name__ == "__main__":
    main()
