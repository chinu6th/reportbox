"""Create a new application (any business domain) and make it the active one.

Writes, without touching any existing application:
  config/apps/<app_id>.yaml              the application profile
  config/databases.yaml                  a new connection profile (only when connection details are given)
  knowledge/<app_id>/overview.md         the domain description the user writes
  knowledge/<app_id>/glossary.yaml       the business terms (may start empty and grow later)
  knowledge/<app_id>/policy.yaml         data policy: blocked / personal columns, balances, snapshot dates

delete_application() removes an application again (see its docstring for what is kept).

Then, optionally: draft knowledge/<app_id>/data_dictionary.yaml from the live database (read-only) and
build the knowledge index. Nothing about the domain is assumed: every term comes from what the user enters,
the database catalog and the knowledge files.

Usage:
    python -m src.tools.new_app --id retail_sales --name "Retail Sales" \
        --description "Store sales, returns and stock by product and region" \
        --db-host localhost --db-name sales --db-user report_reader --db-password-env SALES_DB_PASSWORD \
        --draft-dictionary --build-index
    python -m src.tools.new_app --id retail_sales --name "Retail Sales" --db-profile existing_profile
    python -m src.tools.new_app --delete retail_sales [--delete-reports] --actor alice
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from ..config import (ROOT, config_dir, forget_active_app, is_active_choice, list_apps, path_setting,
                      save_active_app)
from ..observability.errors import ConfigError

APP_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
TERM_KINDS = ("measure", "dimension", "entity", "time")
TEMPLATES = ROOT / "config" / "app_template"   # comment headers of the new knowledge files
PROFILE_MARKER = "# added by src.tools.new_app (use a READ-ONLY login)"


def _template(name: str) -> str:
    path = TEMPLATES / name
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def suggest_app_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    slug = slug if slug[:1].isalpha() else f"app_{slug}"
    return slug[:40] or "my_app"


def _profiles() -> dict[str, Any]:
    return yaml.safe_load((config_dir() / "databases.yaml").read_text(encoding="utf-8")) or {}


def database_profiles() -> list[str]:
    return sorted(_profiles())


def _append_profile(name: str, connection: dict[str, Any]) -> None:
    """Appended as text so the comments of databases.yaml stay intact."""
    schemas = [s.strip() for s in connection.get("schemas", ["public"]) if s.strip()] or ["public"]
    block = {name: {
        "adapter": connection.get("adapter", "postgresql"), "host": connection["host"],
        "port": int(connection.get("port", 5432)), "database": connection["database"],
        "user": connection["user"], "password_env": connection["password_env"], "schemas": schemas,
        "max_rows": 5000, "preview_rows": 500, "statement_timeout_ms": 30000, "lock_timeout_ms": 5000,
    }}
    path = config_dir() / "databases.yaml"
    text = path.read_text(encoding="utf-8").rstrip("\n")
    path.write_text(text + f"\n\n{PROFILE_MARKER}\n"
                    + yaml.safe_dump(block, sort_keys=False), encoding="utf-8")


def clean_terms(terms: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Glossary entries from the user, keeping only filled-in fields."""
    out = []
    for raw in terms or []:
        term = str(raw.get("term") or "").strip()
        if not term:
            continue
        entry: dict[str, Any] = {"term": term}
        synonyms = raw.get("synonyms") or []
        if isinstance(synonyms, str):
            synonyms = [s.strip() for s in synonyms.split(",")]
        if [s for s in synonyms if s]:
            entry["synonyms"] = [s for s in synonyms if s]
        entry["maps_to"] = str(raw.get("maps_to") or "").strip() or None
        kind = str(raw.get("kind") or "").strip().lower()
        if kind in TERM_KINDS:
            entry["kind"] = kind
        if str(raw.get("definition") or "").strip():
            entry["definition"] = str(raw["definition"]).strip()
        if raw.get("ambiguous") or not entry["maps_to"] and not entry.get("definition"):
            entry["ambiguous"] = True  # a term without a target or a definition must be clarified, not guessed
        out.append(entry)
    return out


def _columns(value: Any) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    return [v.strip() for v in value or [] if v and v.strip()]


def create_application(app_id: str, display_name: str, *, description: str = "",
                       database_profile: str | None = None, connection: dict[str, Any] | None = None,
                       terms: list[dict[str, Any]] | None = None, pii_columns: Any = None,
                       denied_columns: Any = None, balance_columns: Any = None, snapshot_columns: Any = None,
                       activate: bool = True, root: Path = ROOT) -> dict[str, Path]:
    """Create the files of a new application. Returns the paths written."""
    if not APP_ID.match(app_id or ""):
        raise ConfigError(f"Application id '{app_id}' must be 2-41 characters: lower-case letters, digits and _, "
                          "starting with a letter")
    if app_id in list_apps():
        raise ConfigError(f"Application '{app_id}' already exists (config/apps/{app_id}.yaml)")
    if not display_name.strip():
        raise ConfigError("Give the application a name")
    knowledge = root / "knowledge" / app_id
    if knowledge.exists() and any(knowledge.iterdir()):
        raise ConfigError(f"knowledge/{app_id}/ already has files; choose another id")
    profiles = _profiles()
    if connection:
        missing = [k for k in ("host", "database", "user", "password_env") if not str(connection.get(k) or "").strip()]
        if missing:
            raise ConfigError(f"Database connection is missing {missing}")
        if not re.match(r"^[A-Z][A-Z0-9_]*$", connection["password_env"]):
            raise ConfigError("The password variable name must be upper case, e.g. SALES_DB_PASSWORD "
                              "(its value goes in .env, never in a config file)")
        database_profile = database_profile or f"{app_id}_db"
        if database_profile in profiles:
            raise ConfigError(f"Database profile '{database_profile}' already exists; choose it instead")
    elif not database_profile or database_profile not in profiles:
        raise ConfigError(f"Choose an existing database profile {sorted(profiles)} or give connection details")

    written: dict[str, Path] = {}
    if connection:
        _append_profile(database_profile, connection)
        written["databases"] = config_dir() / "databases.yaml"
    knowledge.mkdir(parents=True, exist_ok=True)

    overview = knowledge / "overview.md"
    overview.write_text(_template("overview.md").replace("{name}", display_name.strip())
                        .replace("{description}", description.strip()), encoding="utf-8")
    glossary = knowledge / "glossary.yaml"
    glossary.write_text(_template("glossary.yaml") + yaml.safe_dump(
        {"version": f"{app_id}-glossary-1", "terms": clean_terms(terms)}, sort_keys=False, allow_unicode=True),
        encoding="utf-8")
    policy = knowledge / "policy.yaml"
    policy.write_text(
        _template("policy.yaml")
        + yaml.safe_dump({"version": f"{app_id}-policy-1", "denied_columns": _columns(denied_columns),
                          "pii_columns": _columns(pii_columns), "pii_masking": "pseudonym", "denied_functions": [],
                          "balance_columns": _columns(balance_columns),
                          "snapshot_columns": _columns(snapshot_columns)}, sort_keys=False), encoding="utf-8")
    profile = config_dir() / "apps" / f"{app_id}.yaml"
    profile.write_text(
        f"# Application profile: {display_name} (created by src.tools.new_app).\n"
        + yaml.safe_dump({"app_id": app_id, "display_name": display_name.strip(), "database_profile": database_profile,
                          "knowledge_dir": f"knowledge/{app_id}", "rag_collection": app_id, "prompt_set": "default",
                          "policy_file": f"knowledge/{app_id}/policy.yaml",
                          "glossary_file": f"knowledge/{app_id}/glossary.yaml"}, sort_keys=False),
        encoding="utf-8")
    written.update(profile=profile, overview=overview, glossary=glossary, policy=policy)
    if activate:
        save_active_app(app_id)
    return written


# --------------------------------------------------------------------------- deleting an application
def _app_profile(app_id: str) -> dict[str, Any]:
    path = config_dir() / "apps" / f"{app_id}.yaml"
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}  # a broken profile can still be deleted


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return path.resolve() != parent.resolve()
    except ValueError:
        return False


def _remove_profile_block(name: str) -> bool:
    """Remove a database profile that new_app appended (marker comment + block), keeping the rest as text."""
    path = config_dir() / "databases.yaml"
    lines = path.read_text(encoding="utf-8").splitlines()
    for i in range(len(lines) - 1):
        if lines[i].strip() == PROFILE_MARKER and lines[i + 1].rstrip() == f"{name}:":
            end = i + 2
            while end < len(lines) and (lines[end].startswith((" ", "\t", "-")) and lines[end].strip()):
                end += 1
            start = i - 1 if i > 0 and not lines[i - 1].strip() else i  # the blank line before the marker
            kept = lines[:start] + lines[end:]
            path.write_text("\n".join(kept).rstrip("\n") + "\n", encoding="utf-8")
            return True
    return False


def application_footprint(app_id: str, root: Path = ROOT) -> dict[str, Any]:
    """What deleting ``app_id`` would remove and keep, without changing anything."""
    if app_id not in list_apps():
        raise ConfigError(f"Application '{app_id}' does not exist (config/apps/{app_id}.yaml)")
    profile = _app_profile(app_id)
    knowledge = root / str(profile.get("knowledge_dir") or f"knowledge/{app_id}")
    db_profile = str(profile.get("database_profile") or "")
    shared_with = [a for a in list_apps() if a != app_id and _app_profile(a).get("database_profile") == db_profile]
    text = (config_dir() / "databases.yaml").read_text(encoding="utf-8")
    created_here = f"{PROFILE_MARKER}\n{db_profile}:" in text
    reports = path_setting("reports_dir", "reports") / app_id
    report_ids = sorted(p.name for p in reports.iterdir() if p.is_dir()) if reports.is_dir() else []
    return {
        "app_id": app_id, "display_name": profile.get("display_name", app_id),
        "profile_file": config_dir() / "apps" / f"{app_id}.yaml",
        "knowledge_dir": knowledge if _inside(knowledge, root / "knowledge") and knowledge.is_dir() else None,
        "index_dir": (lambda d: d if d.is_dir() else None)(path_setting("vector_store_dir", "vector_store") / app_id),
        "database_profile": db_profile if db_profile and created_here and not shared_with else None,
        "database_profile_kept": db_profile if db_profile and not (created_here and not shared_with) else None,
        "reports_dir": reports if report_ids else None, "report_ids": report_ids,
        "active": is_active_choice(app_id),
    }


def delete_application(app_id: str, *, delete_reports: bool = False, actor: str = "system",
                       root: Path = ROOT) -> dict[str, Any]:
    """Remove an application: its profile, knowledge folder, knowledge index, the database profile that
    new_app created for it (only when no other application uses it) and, if asked, its frozen reports.

    Kept on purpose: request logs, the audit trail and delivered exports (governance records), and any
    database profile that was not created for this application or that another application uses.
    Refuses when the application has frozen reports and ``delete_reports`` is False.
    If it was the active application and exactly one other application remains, that one becomes active;
    with several left, none is (the studio opens Setup to choose).
    The caller must drop objects built for it first (gateway, MCP client, retriever), as the studio does.
    """
    footprint = application_footprint(app_id, root)
    if footprint["report_ids"] and not delete_reports:
        raise ConfigError(f"Application '{app_id}' has {len(footprint['report_ids'])} frozen report(s) "
                          f"({', '.join(footprint['report_ids'])}). Delete them too, or keep the application")
    _audit_deletion(footprint, actor)

    removed: list[str] = []
    problems: list[str] = []
    for key in ("knowledge_dir", "index_dir", "reports_dir"):
        folder = footprint[key]
        if folder is None:
            continue
        shutil.rmtree(folder, ignore_errors=True)
        (problems if folder.exists() else removed).append(str(folder))
    if footprint["database_profile"] and _remove_profile_block(footprint["database_profile"]):
        removed.append(f"database profile {footprint['database_profile']}")
    footprint["profile_file"].unlink(missing_ok=True)
    removed.append(str(footprint["profile_file"]))

    forget_active_app(app_id)
    now_active = None
    remaining = list_apps()
    if footprint["active"] and len(remaining) == 1:
        try:
            save_active_app(remaining[0])
            now_active = remaining[0]
        except Exception:  # noqa: BLE001 - a broken remaining application is chosen on the Setup page instead
            now_active = None
    return {"removed": removed, "not_removed": problems, "kept_database_profile": footprint["database_profile_kept"],
            "was_active": footprint["active"], "now_active": now_active}


def _audit_deletion(footprint: dict[str, Any], actor: str) -> None:
    """Recorded before anything is removed, with the deleted application's own settings when they still load."""
    from ..audit import audit_event
    from ..config import get_config, load_config
    from ..observability.events import Event

    for loader in (lambda: load_config(footprint["app_id"]), get_config):
        try:
            config = loader()
        except Exception:  # noqa: BLE001 - a broken application must still be deletable
            continue
        audit_event(Event.APP_DELETED, actor=actor, config=config, deleted_app=footprint["app_id"],
                    reports=footprint["report_ids"], database_profile=footprint["database_profile"])
        return


def draft_dictionary(app_id: str) -> Path:
    """Draft knowledge/<app>/data_dictionary.yaml from the live database (read-only login)."""
    from .draft_dictionary import build_draft

    path = ROOT / "knowledge" / app_id / "data_dictionary.yaml"
    path.write_text("# DRAFT from the live database catalog: review the meanings before relying on them.\n"
                    + yaml.safe_dump(build_draft(None), sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def run_index_builder() -> subprocess.CompletedProcess:
    """Run the offline index builder as its own process (P4: the running app never imports it)."""
    from ..config import child_process_env

    return subprocess.run([sys.executable, "-m", "src.rag.build_index"], cwd=ROOT, env=child_process_env(),
                          capture_output=True, text=True, timeout=1800)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a new ReportBox application for your domain.")
    parser.add_argument("--id", help="application id (default: from the name)")
    parser.add_argument("--name", help="display name, e.g. 'Retail Sales' (required to create)")
    parser.add_argument("--delete", metavar="APP_ID", help="delete this application instead of creating one")
    parser.add_argument("--delete-reports", action="store_true", help="with --delete: also delete its frozen reports")
    parser.add_argument("--actor", default="cli", help="who is deleting (recorded in the audit trail)")
    parser.add_argument("--description", default="", help="what the business does, in a few sentences")
    parser.add_argument("--db-profile", help="an existing profile in config/databases.yaml")
    parser.add_argument("--db-host")
    parser.add_argument("--db-port", type=int, default=5432)
    parser.add_argument("--db-name")
    parser.add_argument("--db-user", help="a READ-ONLY login")
    parser.add_argument("--db-password-env", help="name of the .env variable holding the password")
    parser.add_argument("--db-schemas", default="public", help="comma-separated schema allowlist")
    parser.add_argument("--glossary", type=Path, help="a YAML file with a 'terms' list to start the glossary")
    parser.add_argument("--draft-dictionary", action="store_true", help="draft the data dictionary from the database")
    parser.add_argument("--build-index", action="store_true", help="build and activate the knowledge index")
    args = parser.parse_args(argv)
    if args.delete:
        result = delete_application(args.delete, delete_reports=args.delete_reports, actor=args.actor)
        for path in result["removed"]:
            print(f"   removed: {path}")
        for path in result["not_removed"]:
            print(f"NOT removed (in use? close the studio and retry): {path}")
        if result["kept_database_profile"]:
            print(f"      kept: database profile {result['kept_database_profile']} (shared or not created by new_app)")
        if result["now_active"]:
            print(f"Active application is now {result['now_active']}.")
        elif result["was_active"]:
            print("No application is active now: choose one on the Setup page.")
        return 1 if result["not_removed"] else 0
    if not args.name:
        parser.error("--name is required to create an application")

    connection = None
    if args.db_host:
        connection = {"host": args.db_host, "port": args.db_port, "database": args.db_name, "user": args.db_user,
                      "password_env": args.db_password_env, "schemas": args.db_schemas.split(",")}
    terms = (yaml.safe_load(args.glossary.read_text(encoding="utf-8")) or {}).get("terms") if args.glossary else None
    app_id = args.id or suggest_app_id(args.name)
    written = create_application(app_id, args.name, description=args.description, database_profile=args.db_profile,
                                 connection=connection, terms=terms)
    for what, path in written.items():
        print(f"{what:>10}: {path}")
    print(f"Active application: {app_id}")
    if args.draft_dictionary:
        print(f"dictionary: {draft_dictionary(app_id)}  (review it)")
    if args.build_index:
        result = run_index_builder()
        print((result.stdout or result.stderr).strip())
        if result.returncode:
            return result.returncode
    else:
        print("Next: add terms to the glossary, then build the index: python -m src.rag.build_index")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
