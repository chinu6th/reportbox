# Database Adapter Capability Matrix

An adapter counts as **supported** only when its integration tests pass against a real database of that family. Adapters are listed in `src/db/adapters/__init__.py`, and connection profiles live in `config/databases.yaml`.

| Adapter | Status | Versions tested | Driver | sqlglot dialect | Read-only enforcement | Timeout | Explain | Cancel | Parameters |
|---|---|---|---|---|---|---|---|---|---|
| `postgresql` | ✅ Supported (Phase 2) | PostgreSQL 18.6 (Windows) | psycopg 3.3 | `postgres` | Least-privilege role (`reportbox_reader`: CONNECT, USAGE, SELECT on allowlisted tables) + role default `default_transaction_read_only=on` + session option + explicit `READ ONLY` transaction | `statement_timeout` and `lock_timeout` per transaction (+ role defaults) | `EXPLAIN (FORMAT JSON)` (no `ANALYZE`) | `cancel_safe()` | `:name` → `%(name)s` |
| `sqlite` | Future | — | sqlite3 | `sqlite` | `mode=ro` URI | progress handler | `EXPLAIN QUERY PLAN` | interrupt | `:name` |
| `mysql` | Future | — | PyMySQL | `mysql` | read-only user + `START TRANSACTION READ ONLY` | `max_execution_time` | `EXPLAIN FORMAT=JSON` | `KILL QUERY` | `%(name)s` |
| `mssql` | Future | — | pyodbc + ODBC 18 | `tsql` | read-only login + `ApplicationIntent=ReadOnly` | query timeout | `SET SHOWPLAN_XML` | `cancel()` | `?` (converted) |
| `oracle` | Future | — | oracledb | `oracle` | read-only user + `SET TRANSACTION READ ONLY` | `call_timeout` | `EXPLAIN PLAN` | `cancel()` | `:name` |

## How to add an adapter

1. Create `src/db/adapters/<name>.py` with a class implementing `DatabaseAdapter` (`capabilities`, `introspect`, `explain`, `execute`, optional `cancel`/`close`). Use the strongest read-only mechanism the database offers.
2. Add an `AdapterSpec` entry in `src/db/adapters/__init__.py` (module, class name, sqlglot dialect).
3. Add the dialect's function denylist to `DENIED_FUNCTIONS` in `src/safety/sql_validator.py`.
4. Add a profile to `config/databases.yaml` and point an application at it.
5. Run the generic adapter contract suite (`tests/integration/test_postgres_adapter.py` is the template) against the new database, and update this table.

Nothing outside `src/db/adapters` imports a database driver. `tests/unit/test_architecture.py` enforces this.
