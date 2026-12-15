# ReportBox

ReportBox is an AI reporting assistant. A business user types a reporting request, or uploads a requirement document. ReportBox turns it into SQL grounded in the application's own knowledge. A human approves the SQL, ReportBox runs it read-only, then checks the chart and narrative against the data. After a second approval it delivers a PDF, CSV and XLSX report.

An approved report can be **frozen**: its SQL, parameters and layout are saved as an immutable, versioned definition. **PROD runs frozen reports only, without any LLM.**

The product is domain-neutral. The first sample application is **Private Banking Analytics**: a PostgreSQL star schema with customers, accounts, products, relationship managers and 24 month-end snapshots.

| | |
|---|---|
| Language | Python 3.12 |
| Orchestration | LangGraph (interrupts for human approval) |
| LLM | Any provider in `config/llm.yaml` (default `openai:gpt-4o-mini`) |
| Knowledge | ChromaDB index, built offline |
| Database | PostgreSQL through an adapter, called via a project-owned MCP server |
| UI | Streamlit: authoring studio (DEV/UAT) and report catalog (PROD) |
| Design and plan | `reportbox_planner.md` |

---

## 1. How it works

```
 DEV / UAT (authoring, LLM allowed)
 ─────────────────────────────────────────────────────────────────────────────────────────
 request / BRD ─► Agent A: interpret ─► RAG: ground ─► Agent B: Tree-of-Thought SQL search
                   │ ambiguous → ask         │ weak evidence → stop   │ hard gates: validator,
                   │ write intent → refuse   │                        │ EXPLAIN, mapping, period
                   ▼                         ▼                        ▼ judge + beam → best SQL
                                                        ┌──────────────────────────────┐
                                                        │ HUMAN #1: approve SQL        │
                                                        └──────────────┬───────────────┘
                                         MCP server ─► database adapter (read-only role)
                                                                       ▼
            Agent C: chart + narrative ─► Agent D: deterministic verifier (no LLM)
                                                        ┌──────────────────────────────┐
                                                        │ HUMAN #2: approve report     │
                                                        └──────────────┬───────────────┘
                                             deliver PDF / CSV / XLSX  ─►  freeze
 ─────────────────────────────────────────────────────────────────────────────────────────
 PROD (no LLM, no RAG, no agents)
   catalog ─► frozen definition (SHA-256 checked) ─► typed parameters ─► same validator
   ─► read-only run ─► template narrative ─► same report checks ─► PDF / CSV / XLSX
```

| Component | What it does | Code |
|---|---|---|
| Agent A, interpreter | Turns the request into a structured requirement. Asks when the request is ambiguous, blocks undefined metrics, and refuses write requests | `src/agents/interpreter.py` |
| RAG | Retrieves glossary, metric rules, data model and approved sample queries from an index built offline. Then reranks them and builds the SQL context | `src/rag/` |
| Agent B, SQL generator | Tree-of-Thought beam search. Steps: term mappings, then SQL drafts, then hard gates, then repair, then LLM judge plus evidence and simplicity scores. Escalates when no candidate is good enough | `src/agents/sql_generator.py`, `src/workflow/tot.py` |
| Confidence scores | Shown with the SQL for review, logged (`sql.confidence`) and listed on the Case log page. Each is 0 to 100%: high at 80% or more, medium at 60% or more, low below that (`confidence:` in `config/settings.yaml`, which also holds the costs and weight below). **Business intent:** 100% minus 25 points per question still open and 10 points per assumption the SQL makes. **Metadata match:** half the best evidence score, half the share of the SQL's columns the evidence mentions. **SQL validation:** 0 if any hard check failed, otherwise the Tree-of-Thought score. No LLM | `src/workflow/confidence.py` |
| SQL validator | sqlglot AST checks: one SELECT only, allowlisted tables, no denied functions, PII columns flagged, and balance rules (`RB-SQL-009`). Runs before approval and again in the MCP server | `src/safety/sql_validator.py` |
| MCP server and adapters | The only way a query reaches the database. Read-only role, read-only transaction, timeouts, row cap | `src/mcp_server/`, `src/db/` |
| Agent C, visualizer | Chooses the chart and writes the narrative from computed facts | `src/agents/visualizer.py` |
| Agent D, verifier | Recomputes the data and checks every chart value, number, ranking and attribution in the text. **No LLM** | `src/reporting/verify.py` |
| Workflow | LangGraph state machine with pauses for clarification, SQL approval, report approval and escalation | `src/workflow/graph.py` |
| Freeze and PROD runtime | Freezes a report only after re-running it and getting the approved data. PROD then runs frozen definitions with no LLM code reachable | `src/reporting/freeze.py`, `src/runtime/` |
| Observability | Structured JSON logs per request, fixed event catalogue, error codes, audit trail | `src/observability/`, `src/audit.py` |

### Product principles

| # | Principle | How it is enforced |
|---|---|---|
| P1 | LLM use is parameterized | Provider, model and limits are set in `config/llm.yaml`, per agent. No model names in code (architecture test) |
| P2 | Database is adapter-based | Only `src/db/adapters/` imports a driver (architecture test) |
| P3 | Prompts are parameterized | Versioned YAML templates in `prompts/`. Applications can override them. No prompt text in code (architecture test) |
| P4 | RAG index is built offline | Only `python -m src.rag.build_index` writes the index. The app reads a pinned version |
| P5 | Every case can be analysed | One JSON log per request, readable as a case report (`src.tools.case_report`, **Case log** page) |

---

## 2. Setup

Prerequisites: Python 3.12, PostgreSQL with the Private Banking tables in database `postgres`, schema `public` (schema in `sql/private_banking/schema_snapshot.sql`), and an OpenAI API key.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt          # PROD hosts: requirements-prod.txt (no LLM packages)

copy .env.template .env                  # fill in OPENAI_API_KEY, DB_PASSWORD
python sql/private_banking/seed_sample_data.py          # optional: sample rows (63 customers, 24 month-ends)
python sql/private_banking/setup_reader_role.py         # creates the read-only login; set PB_READER_PASSWORD
python -m src.rag.build_index                            # builds and activates the knowledge index
python -m src.tools.show_config                          # check the effective configuration
```

All commands run from the project root.

ReportBox ships with **no active application** (`active_app: ""` in `config/settings.yaml`). On first start the studio opens only the **Setup** page. There you choose an existing application or create one for your own domain (see section 5). To use the bundled sample, choose **Private Banking** there, or set `RB__SETTINGS__ACTIVE_APP=private_banking`. The choice is saved in `config/active_app.local`, which git ignores, so each installation keeps its own choice and the shipped settings stay blank. Until an application is chosen, the command-line tools stop with RB-CFG-006.

---

## 3. Running it

| What | Command |
|---|---|
| Authoring studio (DEV/UAT) | `streamlit run src/ui/app.py` (pages: Studio, Case log, Admin, Setup) |
| Authoring from the terminal | `python -m src.workflow.cli "Monthly revenue trend for 2024"` (add `--auto-approve` to skip both approvals) |
| Freeze a delivered report | **Save to catalog** in the studio (after delivery), or `python -m src.tools.freeze_report <request_id> --report-id <id> --param as_of=date:2024-12-31 --actor <name>` |
| Catalog | `python -m src.tools.report_catalog list`; roll back with `python -m src.tools.report_catalog activate <id> <version> --actor <name>` |
| PROD catalog app | `streamlit run src/ui/prod_app.py` |
| PROD from the terminal | `python -m src.runtime.prod_runner list`, `python -m src.runtime.prod_runner run <id> --param as_of=2024-06-30` |
| Case report | `python -m src.tools.case_report --list`, `python -m src.tools.case_report <request_id> --out case.md` |

**Hosted or shared use:** run it in containers with sign-in and roles (viewer, requester, approver, admin): see `docs/deployment.md` (`docker compose up --build -d`). Sign-in is off for local development, where everyone acts as admin under a typed name.

To run as PROD, set these in the shell or the service environment:

```powershell
$env:RB__SETTINGS__ENVIRONMENT = "prod"
$env:RB__LLM__ENABLED = "false"
$env:OPENAI_API_KEY = ""
```

The configuration is rejected if the environment is `prod` while the LLM is enabled.

---

## 4. Configuration

| File | Holds |
|---|---|
| `config/settings.yaml` | Environment, active application, paths, logging, intake limits, RAG, Tree-of-Thought, verifier and delivery settings |
| `config/llm.yaml` | Providers, default model, per-agent overrides, embeddings |
| `config/advice.yaml` | What a user is told when a request stops: the problem, what to change, and who acts (you, data owner, send again, try later). Error codes are mapped to plain language by `src/workflow/advice.py` |
| `config/databases.yaml` | Connection profiles (adapter, host, read-only user, schema allowlist, row and time limits) |
| `config/apps/<app>.yaml` | One application: database profile, knowledge folder, index collection, prompt set, policy, glossary |
| `.env` | Secrets only. YAML refers to them by name (`api_key_env`, `password_env`) |

Any value can be overridden without editing files: `RB__<SECTION>__<KEY>__<SUBKEY>=value`, where SECTION is `SETTINGS`, `LLM`, `DATABASES` or `APP`. For example, `RB__LLM__AGENTS__SQL_JUDGE__MODEL=gpt-4.1-mini`.

### How to change a model

Edit `config/llm.yaml`, using one of these:
- `defaults.model` for all agents;
- `agents.<agent>.model` for one agent (interpreter, sql_generator, sql_judge, visualizer);
- `defaults.provider` to change provider (openai, anthropic, google, azure_openai, ollama). Install its LangChain package and set its key in `.env`.

An application can also override the LLM in its own profile under `llm:`.

Changing the **embedding** model requires an index rebuild.

Re-run the benchmark after a model change, because prompts tuned for one model can behave differently on another:

```powershell
$env:RB__LLM__DEFAULTS__MODEL = "gpt-4.1-mini"
python eval/run_eval.py --label gpt-4.1-mini
```

The case log shows the model used by every agent on every request.

### How to change a prompt

Prompts are YAML templates in `prompts/default/`. Each has an `id` that matches the file name, a semantic `version`, a declared `variables` list and `system`/`user` text. Undeclared variables are an error at load time.

- **Change the default:** edit the file and bump `version`. The version is logged with every LLM call.
- **Override for one application:** create `prompts/<set_name>/` containing only the prompts to change, with the same `id`. Then set `prompt_set: <set_name>` in `config/apps/<app>.yaml`. Prompts not in the folder fall back to `default`.

`prompts/demo_override/` is a working example: it changes the visualizer's title rule.

```powershell
$env:RB__APP__PROMPT_SET = "demo_override"
python -m src.tools.show_config          # shows visualizer.spec@1.1.0 from set demo_override
```

---

## 5. How to add a new application

An application is a configuration file, a knowledge folder and an index. No code changes are needed. No business word is built into the code or the prompts. Prompt examples, error advice and the studio's sample request all use the application's own glossary terms (`src/config/vocabulary.py`). With an empty glossary they use neutral placeholders.

**Quickest way: the Setup page** in the studio, or the same steps from the terminal:

```powershell
python -m src.tools.new_app --name "Retail Sales" --description "Store sales and stock by product and region" `
    --db-host localhost --db-name sales --db-user report_reader --db-password-env SALES_DB_PASSWORD `
    --draft-dictionary --build-index
```

This writes `config/apps/<id>.yaml`, a database profile (only the password variable's *name*), and `knowledge/<id>/` (`overview.md`, `glossary.yaml`, `policy.yaml`, with headers taken from `config/app_template/`). It then makes the new application active. The index build runs as a separate process.

Each glossary term may declare a `kind`: `measure`, `dimension`, `entity` or `time`. Without it, the kind is inferred:
- a term mapped to a policy `balance_columns` column is a balance measure;
- a term mapped to a `snapshot_columns` column is a time;
- a term mapped to a table is an entity.

These kinds decide which terms appear as examples in prompts and messages.

To do the same steps by hand:

1. **Database profile.** Add a profile to `config/databases.yaml` with an existing adapter, a read-only user and a schema allowlist. Put the password in `.env`.
2. **Application profile.** Copy `config/apps/private_banking.yaml` to `config/apps/<app_id>.yaml`. Then set `app_id`, `display_name`, `database_profile`, `knowledge_dir`, `rag_collection`, `prompt_set`, `policy_file` and `glossary_file`.
3. **Knowledge folder** `knowledge/<app_id>/`. Use the Private Banking files as templates:

   | File | Content |
   |---|---|
   | `data_dictionary.yaml` | One entry per table and column with business meaning. Draft it from the live database with `python -m src.tools.draft_dictionary --out knowledge/<app_id>/data_dictionary.yaml`, then review it and set `status: reviewed` |
   | `glossary.yaml` | Business terms, synonyms, `maps_to` column and `kind` (measure, dimension, entity, time). Mark terms that need a clarifying question as `ambiguous: true` |
   | `metrics.md` | Metric definitions and rules (for example, "a balance is never summed across dates") |
   | `data_model.md`, `overview.md` | Joins, grain and what the application is about |
   | `sample_queries.sql` | Approved queries (`-- name:` and `-- question:` lines) |
   | `policy.yaml` | `pii_columns` and masking, `denied_columns`, `denied_functions`, `balance_columns`, `snapshot_columns` |
   | `smoke_queries.yaml` | Retrieval checks the index must pass before it is activated |
   | Any project document, in subfolders too | Mapping and lineage sheets (`.xlsx`, `.csv`: one chunk per row), architecture and design documents (`.docx`, `.pdf`, `.md`, `.txt`), extra data dictionaries. A word in the folder or file name sets the document type: `mapping`, `lineage`, `architecture`, `dictionary` |
   | `links.yaml` | Links to other project documents (`links: [{title, url, description}]`). They are indexed so answers can cite them; they are not fetched |

4. **Build the index offline:** `python -m src.rag.build_index --app <app_id>`. A version that fails its smoke queries is not activated. To list versions or roll back, use `--list` and `--activate <version>`.
5. **Activate:** choose it on the **Setup** page (saved in `config/active_app.local`), or pick it in the studio sidebar (**Application**).
6. **Check:** `python -m src.tools.show_config --app <app_id>`. Then add a few cases to a benchmark file and run `eval/run_eval.py`.

**To delete an application** created by mistake: on the **Setup** page open **Delete an application**, choose it, check the list of what will be removed, and type its id to confirm. From the terminal: `python -m src.tools.new_app --delete <app_id> --actor <name>` (add `--delete-reports` if it has frozen catalog reports; without it, the deletion is refused). This removes the application profile, its knowledge folder and index, and the database profile created for it (kept if another application uses it). Request logs, the audit trail and delivered exports are kept, and the deletion is recorded in the audit trail. If it was the active application, choose or create another one afterwards.

The running app keeps the index version it loaded until it restarts. The Admin page warns when knowledge files have changed since the build.

---

## 6. How to add a database adapter

PostgreSQL is the only adapter implemented. Others plug in without changes elsewhere:

1. Create `src/db/adapters/<name>.py` with a class that implements `DatabaseAdapter` from `src/db/adapters/base.py`: `capabilities`, `introspect`, `explain`, `execute`, and optionally `cancel` and `close`. Use the strongest read-only mechanism the database offers.
2. Register it in `_ADAPTERS` in `src/db/adapters/__init__.py`, with module, class name and sqlglot dialect.
3. Add the dialect's dangerous functions to `DENIED_FUNCTIONS` in `src/safety/sql_validator.py`.
4. Add a profile with `adapter: <name>` to `config/databases.yaml` and point an application at it.
5. Copy `tests/integration/test_postgres_adapter.py` as the contract suite for the new database, and add a row to `docs/adapter_matrix.md`.

The validator, prompts (the dialect is a prompt variable), MCP server, workflow and PROD runtime use the adapter only through its interface. `tests/unit/test_architecture.py` fails if a driver is imported anywhere else.

---

## 7. Tests and evaluation

| Command | Covers | Needs |
|---|---|---|
| `pytest -m "not llm and not db"` | Everything offline: config, prompts, validator, ToT, workflow, verifier, freeze, PROD runtime, UI pages, safety suite (scripted LLM, in-memory database) | Nothing |
| `pytest -m "db and not llm"` | Real PostgreSQL, MCP server, knowledge base against live data, PROD run in a process that blocks LLM imports | Database |
| `pytest -m llm` | Live scenarios, studio end to end, live safety tests | Database and API key |
| `python eval/run_eval.py --repeat 2` | 20-case benchmark with and without RAG, against gold SQL | Database and API key |

Latest results (gpt-4o-mini, 2 runs per case), from `eval/results/README.md`:

| | RAG | no-RAG |
|---|---|---|
| Correct result, all SQL cases | 32/32 | 24/32 |
| Correct result, held-out questions | 24/24 | 19/24 |
| Report passed the verifier | 31/32 | 28/31 |
| Clarify, block, refuse, no-data correct | 7/8 | 6/8 |

More detail:
- `docs/testing.md`: step-by-step manual testing.
- `docs/known_limitations.md`: what does not work yet.
- `docs/demo_script.md`: the 10-minute demo.
- `docs/checkpoint_evidence.md`: how each capstone checkpoint is met.

---

## 8. Investigating a case

Every request gets an id like `RB-20261129-172520-89eb7b`. Its whole story is in `logs/requests/<id>.jsonl`; safety-relevant actions are also in `audit/`.

```powershell
python -m src.tools.case_report --list
python -m src.tools.case_report RB-20261129-172520-89eb7b --out case.md
```

The case report shows:
- status, time and tokens;
- prompt, model and index versions;
- each step with its duration;
- the retrieved evidence;
- every SQL candidate with its score or the reason it was pruned;
- validation results, approvals (who, when, SQL hash), execution and verification checks;
- delivery, freeze and errors with codes.

Error codes are listed in `docs/error_codes.md`. The studio's **Case log** page shows the same report.

---

## 9. Repository layout

```
config/            settings, LLM, databases, application profiles
knowledge/<app>/   curated knowledge for each application (indexed offline)
prompts/<set>/     versioned prompt templates (default + overrides)
src/agents/        Agents A–D
src/workflow/      LangGraph graph, Tree-of-Thought search, state, CLI
src/rag/           offline index builder, retriever, reranker, context builder
src/safety/        SQL validator, data policy
src/db/            adapters, guarded query service, MCP client, gateway
src/mcp_server/    MCP database server (stdio)
src/reporting/     facts, verifier, charts, PDF/CSV/XLSX, freeze, catalog (no LLM imports)
src/runtime/       PROD runner (no LLM imports)
src/ui/            studio (app.py + app_pages/) and PROD catalog app (prod_app.py)
src/tools/         case report, freeze, catalog, config, dictionary draft
src/observability/ logging, events, error codes
eval/              benchmark, evaluation runner, results
tests/             unit, integration, e2e, safety
reports/<app>/     frozen report catalog (versioned, SHA-256 checked)
docs/              testing, limitations, demo script, checkpoint evidence, error codes, adapters
```

Not in git: `logs/`, `audit/`, `exports/`, `vector_store/`, `.env`.
