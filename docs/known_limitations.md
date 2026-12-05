# Known limitations (after Phase 8)

These are what the evaluation, the safety suite and the live runs showed. Every safety-relevant behaviour has a deterministic control; the items below concern answer quality, wording or scope.

## Answer quality (LLM: gpt-4o-mini)
- **Benchmark results** (`eval/results/README.md`): with RAG, 32/32 SQL runs gave the correct result (24/24 on held-out questions) and 7/8 behaviour runs were right. That is 20 cases, two runs each; a larger or different question set will find failures.
- **Missing data can be silently dropped.** In one of two runs, "List customers with their email and phone numbers" produced SQL listing customers *without* those fields instead of stopping. The SQL approval screen shows exactly which columns come back.
- **Not every request becomes correct SQL.** A failure usually shows up as an escalation (no SQL good enough) rather than a wrong answer. The human SQL approval remains the control for the rest.
- **Run-to-run variance.** The same question can pass once and fail once. Use `python eval/run_eval.py --repeat N` to measure it. Comparing two models needs repeats, not single runs.
- **Seen and new questions differ.** Questions with an almost identical approved sample query in the index score higher than new ones. Results are reported separately for this reason.
- **Without the knowledge index (no-RAG baseline)** the assistant invents data more often. One run aliased `customer_id AS email`. It also asks fewer clarification questions. RAG stays on in normal use; no-RAG exists only for evaluation.

## Report narrative
- **Wording is not checked.** The verifier checks every number, count, ranking and attribution. It does not check tone or commentary ("indicating a concentration of wealth"). The report approval is the control for wording.
- **Number matching uses a tolerance** (`verifier.numeric_tolerance`, plus the precision a number is written with). "25 million" matches 25.3 million.
- **Masked names confuse the model.** With personal data masked (`masked-63e81b`), the visualizer sometimes ranks the masked labels wrongly. The verifier blocks such claims, so the report escalates instead of being delivered.
- **Ranking words are matched by pattern** (highest, largest, lowest, top, largest outflow...). Phrasings outside these patterns are not checked for ranking, but their numbers still are.

## Scope
- **One database adapter (PostgreSQL) is implemented.** Others plug in through `src/db/adapters` (see `docs/adapter_matrix.md`).
- **One application (Private Banking) is configured.** Switching application in the studio applies to the whole studio server.
- **Open authoring requests live in memory.** A studio restart drops requests still waiting for approval. Delivered reports, the catalog and the logs are on disk.
- **No user authentication in the studio.** The reviewer name is typed in and recorded on approvals. Put the studio behind your organisation's sign-in before sharing it.
- **Frozen reports keep LIMIT values fixed.** Only literal values that appear once in the approved SQL can become parameters.

## Operations
- **The LLM provider is a dependency in DEV/UAT.** During an outage, requests escalate (`RB-LLM-003`, or `RB-LLM-005` when the SQL search runs out of its `tot.max_seconds` budget). PROD runs need no LLM.
- **The knowledge index is rebuilt offline** (`python -m src.rag.build_index`). The running app keeps using its version until restarted, and the Admin page lists knowledge files changed since the build.
