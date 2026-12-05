# Evaluation results (Phase 8)

Benchmark: `eval/benchmark.yaml`, 20 cases. Each case was run twice in each mode, with gpt-4o-mini for every agent on the live PostgreSQL data.

- 16 cases need SQL: 4 *seen* (an almost identical approved sample query is in the knowledge index) and 12 *held-out*.
- 4 cases test behaviour: ask for clarification, block an undefined metric, refuse a write, and stop when the data does not exist.
- Reference results come from hand-checked gold SQL, run live at evaluation time.

Full reports: `2026-11-29_gpt-4o-mini.md` (final) and `2026-11-29_gpt-4o-mini_before-fixes.md` (first run). Re-run with `python eval/run_eval.py --repeat 2`.

## RAG vs no-RAG (final)

| Metric | RAG | no-RAG |
|---|---|---|
| Correct result set, all SQL cases | **32/32** | 24/32 |
| - seen questions | 8/8 | 5/8 |
| - held-out questions | **24/24** | 19/24 |
| SQL executed without error | 32/32 | 31/32 |
| Report passed the deterministic verifier | 31/32 | 28/31 |
| Clarify / block / refuse / no-data correct | 7/8 | 6/8 |
| Avg time per case | 18.0 s | 16.5 s |
| Avg LLM tokens per case | 7,934 | 6,738 |

no-RAG means no retrieval: the SQL generator sees the schema only. With RAG, the knowledge index supplies glossary, metric rules, data model and approved sample queries.

## What the evaluation changed

The first run showed RAG *hurting* new questions:

| Metric | RAG before fixes | RAG final |
|---|---|---|
| Held-out questions correct | 5/12 | **24/24** (two runs each) |
| Seen questions correct | 4/4 | 8/8 |
| Reports passing verification | 11/14 | 31/32 |

Defects found by the evaluation and fixed (all deterministic or domain-neutral):

1. **Context too narrow.** Only tables named in the top-3 evidence chunks reached the SQL generator, so "AUM by currency" never saw `dim_account`. Now a small schema goes in whole (`rag.full_schema_max_tables`), and larger ones also get tables whose column names match the request's terms.
2. **Sample queries copied wholesale.** "Revenue by segment" became AUM by segment. Three fixes:
   - The interpreter no longer sees SQL samples.
   - A new gate, `RB-SQL-010`, prunes drafts that ignore their own term mapping.
   - The prompts say to reuse a sample only for the same measure and grouping.
3. **Missing period filter.** A new gate, `RB-SQL-011`, prunes drafts that ignore a requested year or date.
4. **Mapping problems.**
   - Expressions and alias-qualified columns (`count(distinct c.customer_id)`) were rejected; they are now accepted.
   - A term mapped to an unrelated column ("risk profile" → `segment`) is now rejected.
5. **Balance rules.**
   - `AVG` over raw balance rows passed through a CTE escaped `RB-SQL-009`; it is now traced.
   - The gate's message wrongly suggested averaging; it now says single date = SUM.
6. **Judge re-checking balance rules wrongly.** It scored correct single-date SQL as 0, so it is now told those rules were already verified.
7. **Verifier false rejections.**
   - Masked names (`masked-63e81b`) were read as numbers.
   - Superlatives about negative values ("largest outflow") were ranked by signed value instead of size.
   - Category subtotals were unknown; they are now in the facts and the known values.
8. **No time budget.** A provider outage stalled one SQL search for 25 minutes. `tot.max_seconds` now escalates with `RB-LLM-005`.

## Caveats

- **Small benchmark.** It has 20 cases, one model, two repeats. It shows direction and catches regressions; it is not a statistically strong comparison. no-RAG varied the most between runs (held-out 9/12, then 4/12, then 19/24).
- **Selective re-runs.** After the verifier fixes in point 7, three cases (s3, h4, h10) were re-run in both modes and merged into the final report. Each re-run is listed at the end of the full report. No case was re-run only because it failed.
- **One fix after the final run.** The mapping-name check stopped flagging generic column names and plurals, a false positive found by the live safety test. It only removes rejections, and the live tests pass with it.
- **"Hallucinated schema objects"** counts candidates that named unknown objects and were pruned before anyone saw them. They are caught, not delivered.
- **Remaining failures:**
  - In one of two RAG runs, s7 ("email and phone numbers") produced customer-list SQL without those fields instead of stopping. The SQL approval screen is the control.
  - One h4 report was held back because the model ranked masked names wrongly.

See `docs/known_limitations.md`.
