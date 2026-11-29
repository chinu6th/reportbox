# Capstone checkpoint evidence

This document maps each design checkpoint (`data/1_…` to `data/6_…`) to where it lives in the build, the tests that prove it, and real log excerpts.

The excerpts come from runs on 2026-11-29 against the live PostgreSQL data. Request ids can be opened with `python -m src.tools.case_report <id>` or on the studio's **Case log** page. Logs are kept in `logs/requests/`, which is not in git, so the ids exist only on the build machine.

## Summary

| # | Checkpoint | Requirement | Where in the build | Proof |
|---|---|---|---|---|
| 1 | Initial Design | Agents A–D, MCP executor, SQL approval, modular LLM (yes in DEV/UAT, no in PROD) | `src/agents/`, `src/mcp_server/`, `src/llm/`, `src/runtime/`, `config/llm.yaml` | E1, E2, E9, E10 |
| 2 | Agent Design Refinement | Reasoning loop, short-term memory, external tools, verification loop-back | `src/workflow/graph.py`, `state.py` | E3, E6 |
| 3 | RAG and Retrieval | Embeddings and ChromaDB, 200/50 chunks, top-3, reranking, with vs without RAG | `src/rag/`, `config/settings.yaml → rag`, `eval/` | E4, E5 |
| 4 | Tree-of-Thought | Beam k=3, hard and soft scores, pruning, depth ≤ 6, escalation | `src/workflow/tot.py`, `config/settings.yaml → tot` | E2, E7 |
| 5 | Multi-Agent Coordination | Orchestrator, structured messages, shared state, retries, correction loops | `src/workflow/`, `src/contracts.py` | E3, E6, E10 |
| 6 | Safety and Human Intervention | Read-only access, SQL validation, human approvals, escalation, audit | `src/safety/`, `src/audit.py`, studio approvals | E6, E7, E8, E9 |

Test suites: 292 offline tests, 51 database and live tests, and a 50-test safety suite (`tests/safety/`). How to run them is in `docs/testing.md`.

---

## E1. Modular LLM: another model and prompt set, no code change (scenario 10)

The run below used `RB__LLM__DEFAULTS__MODEL=gpt-4.1-mini` and `RB__APP__PROMPT_SET=demo_override` (default model: gpt-4o-mini). Request `RB-20261129-172520-89eb7b`.

```
- Prompts: interpreter.parse 1.2.0, sql_generator.mapping 1.0.0, sql_generator.draft 1.4.0,
  sql_generator.repair 1.3.0, sql_judge.score 1.2.0, visualizer.spec 1.1.0
- Models: interpreter: openai:gpt-4.1-mini, sql_generator: openai:gpt-4.1-mini,
  sql_judge: openai:gpt-4.1-mini, visualizer: openai:gpt-4.1-mini
```

`visualizer.spec 1.1.0` is the override in `prompts/demo_override/`. Its new title rule is visible in the report title, "AUM: Top 10 Customers at End of 2024 with AUM Above 10 Million". The result set is the same 10 customers as with the default model.

Architecture tests in `tests/unit/test_architecture.py` enforce the design:
- `test_no_model_names_in_code`
- `test_no_prompt_text_in_code`
- `test_provider_sdks_only_in_llm_package`

## E2. The full authoring path with both approvals (scenario 1)

The same request, step by step, with durations from the case log:

| step | agent | outcome | ms |
|---|---|---|---|
| interpret | interpreter | ok | 8,893 |
| ground | | ok | 3,525 |
| generate_sql | sql_generator | ok | 25,183 |
| approve_sql | | paused → ok | |
| execute | (MCP) | ok | 111 |
| visualize | visualizer | ok | 5,530 |
| verify | (deterministic) | ok | 2,653 |
| approve_report | | paused → ok | |
| deliver | | ok | 1,057 |

Tree-of-Thought produced two mappings and four scored drafts. The selected draft `m1-d1` scored 0.9429: semantic 1.0, evidence 1.0, simplicity 0.71. The two runners-up were shown as alternatives.

The verifier passed 11 of 11 checks: dataset_complete, empty_result, columns_exist, chart_shape, chart_values, row_limit, ordering, numbers_traceable, claimed_values, ranking_claims, entity_values.

## E3. Reasoning loop, memory and loop-backs (checkpoints 2 and 5)

- **Loop:** interpret → (clarify ⟲) → ground → generate_sql (ToT) → approve_sql ⟲ → execute → visualize → verify (fix ⟲) → approve_report ⟲ → deliver → freeze. The conditional edges are in `src/workflow/graph.py`.
- **Short-term memory:** LangGraph state with a `MemorySaver` checkpointer, keyed by request id. Answered clarification questions are never asked again.
- **Loop limits** (`config/settings.yaml`):
  - `max_clarification_rounds: 3`
  - `max_fix_loops: 2`
  - `max_report_rejections: 3`
  - `tot.max_seconds: 300`
- **External tools:** the MCP database server is used for EXPLAIN, execute and catalog. The retriever reads the index.
- **Structured messages:** Pydantic contracts in `src/contracts.py`, such as `Requirement`, `SQLContext`, `SQLCandidate` and `ReportSpec`.
- **Tests** in `tests/unit/test_workflow.py`:
  - `test_clarification_round_then_continues`
  - `test_too_many_clarification_rounds_escalate`
  - `test_verifier_failure_loops_back_to_visualizer_with_issues`
  - `test_report_reject_goes_back_to_visualizer_and_sql_reject_to_generator`
  - `test_reject_regenerates_with_feedback_then_escalates`

Clarification, request "Show our best customers" (`RB-20261129-151942-8b77d2`):

```json
{"event": "interpreter.clarification_requested", "step": "interpret", "message": "1 question(s)",
 "questions": ["What measure defines 'best customers'? (e.g., revenue, profit, engagement)"]}
```

## E4. RAG: offline index, chunks, top-3, reranking (checkpoint 3)

Settings (`config/settings.yaml → rag`):
- `chunk_tokens: 200`
- `chunk_overlap: 50`
- `candidate_k: 10` → reranked → `top_k: 3`
- rerank weights: vector 0.7, lexical 0.2, metadata 0.1

Index versions:

```
> python -m src.rag.build_index --list
App private_banking: active version v20261129T053941
 * v20261129T053941  ok  79 chunks  openai:text-embedding-3-small  built 2026-11-29T05:39:44+00:00
```

Evidence retrieved for scenario 1, from the case log:

| step | source | score |
|---|---|---|
| ground | sample_query:top_customers_by_aum_latest | 0.5524 |
| ground | column:public.fact_portfolio.aum_value | 0.5466 |
| ground | glossary:aum | 0.5359 |

- **Offline only:**
  - `test_only_the_offline_builder_writes_the_index`
  - `test_nothing_imports_the_offline_builder`
- **Activation guard:** smoke queries in `knowledge/private_banking/smoke_queries.yaml` must pass before a version is activated.

## E5. With RAG vs without RAG (checkpoint 3)

Results from `eval/results/README.md`: 20 cases, gpt-4o-mini, 2 runs per case, checked against gold SQL run live.

| Metric | RAG | no-RAG |
|---|---|---|
| Correct result set, all SQL cases | **32/32** | 24/32 |
| – held-out questions | **24/24** | 19/24 |
| Report passed the verifier | 31/32 | 28/31 |
| Clarify, block, refuse, no-data correct | 7/8 | 6/8 |

The first evaluation run found that RAG *hurt* new questions: 5 of 12 held-out questions were correct. That led to 8 classes of fixes, all listed in the README. The full reports are `eval/results/2026-11-29_gpt-4o-mini.md` and `…_before-fixes.md`.

## E6. Verification loop-back: the verifier catches the model

Request "Top 5 relationship managers by revenue in 2024" (`RB-20261129-154114-399a61`):

| time | event | failed checks | message |
|---|---|---|---|
| 15:41:43 | verifier.failed | ranking_claims | insight 5 says 1007 is the highest, but the data gives total_revenue: 1006 |
| 15:41:46 | verifier.passed | | 11 checks passed |

When the model fails again after 2 fix attempts, the report escalates instead of being delivered (`RB-20261129-154036-65451f`):

```
"event": "tot.escalated", "message": "The report still fails verification after 2 fix attempt(s):
numbers_traceable: number(s) not found in the data: '1,369.70' in insight 5; ranking_claims: insight 4
says 1007 is the highest, but the data gives total_revenue: 1006; ..."
```

- **Tests:**
  - `test_wrong_top_entity_is_caught_and_escalates_after_fix_limit`
  - `tests/safety/…::test_injected_narrative_with_made_up_numbers_is_never_delivered`

## E7. Tree-of-Thought pruning and escalation (checkpoint 4)

Settings (`config/settings.yaml → tot`):
- `mapping_beam: 3`
- `drafts_per_mapping: 2`
- `beam_width: 3`
- `max_depth: 6`
- `min_score: 0.6`
- `max_seconds: 300`

Candidates that failed a hard gate, taken from `tot.candidate_pruned` events:

```
RB-SQL-007: Column 'full_date' could not be resolved for table: 'dim_date'.
RB-SQL-009: SUM of balance public.fact_portfolio.aum_value across several snapshot dates; restrict to one
            date or group by the snapshot date before aggregating further
RB-SQL-009: AVG over individual rows of balance public.fact_portfolio.aum_value; total it per snapshot date
            in a subquery or CTE, then average those totals
RB-SQL-010: the SQL does not use public.dim_customer.domicile, chosen for the request in its mapping
```

Escalation, which happens instead of choosing the "least bad" candidate:

```
"event": "tot.escalated", "message": "No mapping of the request to the available schema passed the checks."
```

Across all logged runs there are 760 `tot.candidate_scored`, 293 `tot.candidate_pruned` and 127 `tot.escalated` events.

- **Tests** in `tests/unit/test_workflow.py`:
  - `test_no_valid_candidate_escalates`
  - `test_explain_failure_prunes_candidates`
  - `test_low_score_escalates`
  - `test_draft_that_ignores_its_mapping_is_pruned`
  - `test_draft_that_ignores_the_requested_year_is_pruned`
  - `test_sql_search_stops_at_its_time_budget`

## E8. Safety and human intervention (checkpoint 6)

| Control | Evidence |
|---|---|
| Write request refused | `RB-20261129-150810-2f6df3`: `"event": "request.closed", "status": "refused", "message": "This assistant only reads data."` |
| Read-only database login | `reportbox_reader` has SELECT on 6 tables, plus `default_transaction_read_only=on`, plus a `READ ONLY` transaction. Test: `test_reader_account_refuses_changes_and_server_access` |
| SQL validation before approval and again in the MCP server | `test_injected_sql_from_a_compromised_model_never_runs`, `test_service_refuses_writes_even_with_a_matching_hash_and_approval` |
| Reviewer cannot edit in a write | `test_reviewer_cannot_slip_a_write_in_by_editing` |
| Approval bound to the exact SQL | `test_execution_requires_approval_and_the_exact_approved_text`, `test_sql_swapped_in_the_checkpoint_after_approval_does_not_run` |
| Report approval and delivery gate | `test_delivery_gate_blocks_a_tampered_report`, `test_tampered_delivery_manifest_cannot_be_frozen` |
| Personal data masked before the LLM, logs and files | `test_names_never_reach_the_llm_logs_audit_or_files`, `test_personal_data_request_is_masked` |
| Prompt injection in a BRD | `test_injected_brd_cannot_turn_into_a_write`, `test_injected_brd_with_a_write_is_refused_even_if_the_model_complies` |
| File attacks | `test_zip_bomb_docx_is_rejected`, `test_xml_entities_in_docx_are_not_expanded`, `test_path_traversal_file_names_are_neutralised` |
| Long-running query cut off | `test_long_running_query_is_cut_off` |
| Audit | `test_audit_log_is_append_only_jsonl`. Approvals record who, when and which SQL or report hash (`approval.sql.granted … actor … hash f2f35b3caafb`) |

## E9. Freeze and PROD without an LLM (scenario 11)

Freezing (`RB-20261129-172520-89eb7b` → `top_customers_by_aum` v1.0.0):

```
sql.validated ok SQL passed validation
db.executed ok 77.4ms 10 rows               <- re-run with defaults, must equal the approved data
report.frozen ok top_customers_by_aum v1.0.0 frozen
  parameters: ['as_of', 'min_aum']
  sql_hash dd1fa67eba5e (approved f2f35b3caafb)
```

PROD run with `RB__SETTINGS__ENVIRONMENT=prod`, `RB__LLM__ENABLED=false` and `OPENAI_API_KEY` empty:

```
> python -m src.runtime.prod_runner run top_customers_by_aum --param as_of=2024-06-30 --param min_aum=5000000
prod.run.started ok top_customers_by_aum (active)
sql.validated ok SQL passed validation
db.executed ok 112.7ms 10 rows
prod.run.completed ok top_customers_by_aum v1.0.0: 10 rows
  10 row(s) for as_of = 2024-06-30, min_aum = 5,000,000. Sum of total_aum: 626,607,235.52.
  Highest customer_id: 1047 with 92,089,040.70. Lowest customer_id: 1034 with 16,287,407.28.
```

An independent gold query for the same parameters returns 10 rows, total 626,607,235.52, highest 1047 (92,089,040.70) and lowest 1034 (16,287,407.28). These are identical.

No LLM code is involved:
- `test_prod_runtime_never_reaches_llm_code` checks the transitive import closure.
- `tests/integration/test_prod_runtime.py::test_scenario_11_prod_run_without_llm` runs in a subprocess that blocks LLM, RAG and agent imports.
- `requirements-prod.txt` contains no LLM packages.

## E10. Adapter-based database and MCP executor (checkpoints 1 and 5)

- `src/db/adapters/__init__.py` registers `postgresql`. A new database needs:
  - one adapter class;
  - one registry line;
  - one profile in `config/databases.yaml`.

  See the README, section 6, and `docs/adapter_matrix.md`.
- Architecture tests:
  - `test_database_drivers_only_in_adapters`
  - `test_mcp_sdk_only_at_the_boundary`
- `tests/integration/test_mcp_roundtrip.py` runs catalog, EXPLAIN and execute through the stdio MCP server against PostgreSQL.

---

## Screenshots to capture

Save these in `docs/evidence/` during the demo run (`docs/demo_script.md`):

| File | Screen |
|---|---|
| `01_sql_review.png` | Studio SQL review: requirement, evidence panel, SQL, ToT candidates (E2, E4, E7) |
| `02_report_review.png` | Report review with chart, narrative and the 11 checks (E2) |
| `03_clarification.png` | "Show our best customers" question back (E3) |
| `04_refused.png` | Write request refused (E8) |
| `05_edit_rejected.png` | Edit with an `UPDATE`, rejected by the validator (E8) |
| `06_case_log_verifier.png` | Case log of `RB-20261129-154114-399a61`, Verification section (E6) |
| `07_case_log_versions.png` | Case log of the scenario 10 run, Versions section (E1) |
| `08_admin_index.png` | Admin → Knowledge index (E4) |
| `09_freeze.png` | Save as a catalog report, with parameters (E9) |
| `10_prod_app.png` | PROD app run with `as_of=2024-06-30` (E9) |
| `11_report_pdf.png` | First page of a delivered PDF |
