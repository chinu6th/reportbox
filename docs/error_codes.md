# ReportBox Error Codes

Every failure shown to a user or written to a log carries one of these codes, in the `error_code` field of the JSON log line. Codes are registered in `src/observability/errors.py`. A unit test makes sure every registered code is listed here.

Format: `RB-<AREA>-<NNN>`. Areas are added as phases are built: `INTAKE` (Phase 3), `RAG` (Phase 3), `SQL` and `DB` (Phase 2), `VERIFY` and `DELIVERY` (Phase 5), `FREEZE` and `PROD` (Phase 6), `APPROVAL` (Phases 4-5).

## Configuration

| Code | Meaning | What to do |
|---|---|---|
| RB-CFG-001 | Configuration is invalid (bad value, unknown key, YAML error, missing file) | Fix the file and key named in the message, then restart |
| RB-CFG-002 | A required secret environment variable is not set | Add the named variable to `.env` and restart |
| RB-CFG-003 | The database adapter named in the profile is not available in this build | Use an adapter listed in `docs/adapter_matrix.md` |
| RB-CFG-004 | The application profile does not exist | Create `config/apps/<app>.yaml` or fix `active_app` |
| RB-CFG-005 | An agent asked for an LLM but has no entry under `agents:` | Add the agent to `config/llm.yaml` |
| RB-CFG-006 | No application is set up yet (`settings.active_app` is blank) | Create or choose one on the studio Setup page, or run `python -m src.tools.new_app` |

## LLM

| Code | Meaning | What to do |
|---|---|---|
| RB-LLM-001 | LLM calls are disabled in this environment (`llm.enabled: false`) | Expected in PROD; run LLM steps in DEV/UAT |
| RB-LLM-002 | The model answered but its output did not match the expected schema, even after retries | Check the prompt version and model in the log line; retry or escalate |
| RB-LLM-003 | The provider call failed after all retries (network, key, quota, timeout) | Check the API key, quota, network and provider status |
| RB-LLM-005 | The Tree-of-Thought SQL search used up its time budget (`tot.max_seconds`), usually because the LLM provider is slow or unreachable | Try again later, or raise `tot.max_seconds` |
| RB-LLM-004 | The provider is unknown or its package is not installed | Install the named package or fix `config/llm.yaml` |

## Prompts

| Code | Meaning | What to do |
|---|---|---|
| RB-PROMPT-001 | The prompt id is not in the application's prompt set or `prompts/default` | Add the prompt file or fix the id |
| RB-PROMPT-002 | A variable declared by the prompt was not supplied | Pass every variable in the prompt's `variables` list |
| RB-PROMPT-003 | A prompt file is invalid (YAML, fields, id ≠ file name, undeclared variable) | Fix the prompt file named in the message |

## System

| Code | Meaning | What to do |
|---|---|---|
| RB-SYS-001 | Unexpected internal error (an exception without a ReportBox code) | See the `exception` field in the request log; report a defect |

## SQL validation

Returned by the deterministic validator (`src/safety/sql_validator.py`). The validator runs before human approval and again inside the MCP server, immediately before execution.

| Code | Meaning | What to do |
|---|---|---|
| RB-SQL-001 | SQL is empty or cannot be parsed in the database's dialect | Regenerate or correct the SQL |
| RB-SQL-002 | More than one statement | Submit exactly one query |
| RB-SQL-003 | The statement is not a read-only query (e.g. `COPY`, `SET`, `CALL`, `EXPLAIN`, `VACUUM`, `BEGIN`) | Only `SELECT` / `WITH … SELECT` is allowed |
| RB-SQL-004 | A forbidden construct is present (`INSERT`/`UPDATE`/`DELETE`/DDL anywhere, `SELECT INTO`, `FOR UPDATE`, positional parameters) | Remove it |
| RB-SQL-005 | A forbidden function is used (e.g. `pg_sleep`, `dblink`, `pg_read_file`, `nextval`, `set_config`) | Remove the function |
| RB-SQL-006 | A table is unknown, ambiguous, or outside the allowlisted schemas (e.g. `pgagent`, `pg_catalog`) | Use only tables of the allowlisted schemas |
| RB-SQL-007 | A column is unknown or ambiguous | Use existing columns; qualify ambiguous ones with a table alias |
| RB-SQL-008 | A column is blocked by the application's data policy (`policy.yaml`) | Remove it or ask the data owner for a policy change |
| RB-SQL-009 | A balance column (`balance_columns` in `policy.yaml`) is summed across several snapshot dates, or averaged directly over rows | Total the balance per snapshot date (group by or filter on a `snapshot_columns` column), then aggregate those totals |

## Approval

| Code | Meaning | What to do |
|---|---|---|
| RB-SQL-010 | A Tree-of-Thought draft does not reference a column its own term mapping chose (e.g. it copied a sample query's AUM measure for a revenue request) | Regenerated or repaired automatically; if it persists, rephrase the request |
| RB-SQL-011 | The request names a year or date (e.g. "in 2024") but a Tree-of-Thought draft never mentions it, so it would report all periods | Regenerated or repaired automatically |
| RB-APPROVAL-001 | Execution was requested without an approval reference | Approve the SQL first |
| RB-APPROVAL-002 | The SQL text no longer matches the hash that was approved | Review and approve the changed SQL again |
| RB-APPROVAL-003 | Delivery requested for a report that was not approved, or whose content (spec, data or SQL) changed after approval | Review and approve the current report |

## Access (sign-in and roles)

| Code | Meaning | What to do |
|---|---|---|
| RB-AUTH-001 | The signed-in account is not in the users file and no default role is set | An administrator adds the email or its domain to `config/users.local.yaml` |
| RB-AUTH-002 | The user's role does not allow the action (for example a requester approving SQL) | Ask a user with the required role, or an administrator to change the role |
| RB-AUTH-003 | The approver started the request; separation of duties is on | Another approver reviews it, or set `auth.separate_duties: false` |

## Verification and delivery

| Code | Meaning | What to do |
|---|---|---|
| RB-VERIFY-001 | Agent D found a mismatch between the report and the data (missing column, wrong plotted value, untraceable number, wrong ranking claim, empty result with insights) | Read the failed checks; the visualizer retries up to `workflow.max_fix_loops` times, then the request escalates |
| RB-VERIFY-002 | Delivery requested for a report that has not passed verification | Only verified reports can be delivered; fix and re-verify |
| RB-FREEZE-001 | Freeze requested for a report that was not delivered, or whose approvals or verification no longer match | Freeze only a delivered report; re-run the request if it changed |
| RB-FREEZE-002 | A parameter's value does not appear exactly once as a literal in the approved SQL | Choose a literal that appears once (e.g. the date or threshold), or keep it fixed |
| RB-FREEZE-003 | Running the parameterized SQL with its defaults does not reproduce the approved data | Check the defaults and parameter types; if the data changed since approval, re-run the request |
| RB-PROD-001 | The frozen report or version is not in the catalog | List the catalog with `python -m src.runtime.prod_runner list` |
| RB-PROD-002 | The definition file's SHA-256 differs from the catalog (it was edited after freezing) | Restore the file or freeze a new version; definitions are never edited |
| RB-PROD-003 | The definition was frozen for another application, adapter or dialect | Run it in an environment with the same application and database adapter |
| RB-PROD-004 | A report parameter is missing, unknown, of the wrong type or out of range | Pass the parameters the catalog lists, with their declared types and limits |
| RB-DELIVERY-001 | Writing the PDF/CSV/XLSX failed | Check the exports directory (space, permissions) and the exception in the request log |

## Database

| Code | Meaning | What to do |
|---|---|---|
| RB-DB-001 | Cannot connect (host, port, database, user or password wrong; server down) | Check the database profile and the password variable |
| RB-DB-002 | The query hit `statement_timeout` or was cancelled | Narrow the query, or raise `statement_timeout_ms` in the profile |
| RB-DB-003 | The database rejected or failed the query (permission denied, read-only transaction, SQL error) | Read the database message and SQLSTATE in the log entry |
| RB-DB-004 | The MCP database server could not be started or failed during a call | Check the MCP server command and its stderr / log entries |
| RB-DB-005 | `:name` parameters are missing or unexpected | Pass exactly the parameters the SQL uses |

## Intake (uploaded requirement documents)

| Code | Meaning | What to do |
|---|---|---|
| RB-INTAKE-001 | File type is not in `intake.allowed_extensions` | Upload `.docx`, `.pdf`, `.txt` or `.md` |
| RB-INTAKE-002 | File is larger than `intake.max_file_mb` | Upload a smaller file or raise the limit |
| RB-INTAKE-003 | File is empty | Upload a file with content |
| RB-INTAKE-004 | File content does not match its extension (e.g. a PDF renamed to .docx, binary data in .txt) | Save the file in the format its name says |
| RB-INTAKE-005 | Macro-enabled Word document (contains `vbaProject.bin`) | Save without macros |
| RB-INTAKE-006 | Encrypted or password-protected file | Remove the password |
| RB-INTAKE-007 | No extractable text, e.g. a scanned PDF (OCR is out of scope) | Upload a text-searchable PDF or a DOCX |
| RB-INTAKE-008 | File is corrupted or cannot be read | Re-save or re-export it |

## Retrieval (RAG)

| Code | Meaning | What to do |
|---|---|---|
| RB-RAG-001 | No active knowledge index for the application | Build it offline: `python -m src.rag.build_index` |
| RB-RAG-002 | The active index was built with a different embedding provider/model than `config/llm.yaml` | Rebuild the index, or restore the embedding config |
| RB-RAG-003 | Index build failed (missing or invalid knowledge source) | Fix the source named in the message |
| RB-RAG-004 | The new index version failed its smoke queries and was not activated | Improve the sources or `smoke_queries.yaml`; the previous version stays active |
| RB-RAG-005 | Requested index version does not exist | `python -m src.rag.build_index --list` |
| RB-RAG-006 | Retrieved evidence is too weak or conflicting to ground SQL generation | Clarify the request, or add the missing definition to the knowledge base |
