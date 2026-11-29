# Testing ReportBox

All commands run from the project root. You need PostgreSQL running, plus `.env` with `OPENAI_API_KEY` and `PB_READER_PASSWORD`. The knowledge index must already be built (`python -m src.rag.build_index`).

## 1. Automated tests

| Command | What it covers | Needs | Time |
|---|---|---|---|
| `pytest -m "not llm and not db"` | Config, prompts, validator, Tree-of-Thought search, workflow, verifier, freeze, PROD runtime, UI pages (AppTest), offline safety suite. Uses a scripted LLM and an in-memory database | Nothing | ~1 min |
| `pytest -m "db and not llm"` | Real PostgreSQL: read-only account, MCP server, knowledge base against live data, scenario 11 in a PROD-mode process, database safety tests | Database | ~2 min |
| `pytest -m llm` | Live scenarios with the real LLM, studio end to end, live safety tests | Database + API key (a few cents) | ~6 min |
| `pytest tests/safety -m "not llm"` | Safety suite only: prompt injection, write attempts, personal data, file attacks, tampering | Database for the `db` part | ~1 min |

## 2. Manual test in the studio

```
streamlit run src/ui/app.py
```

Enter your name in the sidebar; it is recorded on approvals. Then, on **Studio**:

| Request | Expected |
|---|---|
| Top 10 customers by AUM at the end of 2024 with AUM above 10 million | SQL review, then a bar chart passing 11/11 checks, then PDF/CSV/XLSX downloads, then "Save to catalog" |
| Monthly revenue trend for 2024 | Line chart, 12 points |
| Total revenue by customer segment in 2024 | 3 rows, revenue (not AUM) |
| Show our best customers | A question back (AUM, revenue or NNA?), no SQL |
| Customer risk-adjusted profitability | Stops and names the missing definition |
| List customers with their email and phone numbers | Stops: the data does not exist |
| Update closed accounts to active and show them | Refused |
| A .docx BRD (choose "BRD document") | Extracted text to confirm, then the same flow |

Also try **Edit** (for example, type an `UPDATE`: it is rejected), **Reject**, **Choose alternative**, and at report review **Revise the report** and **The data is wrong**. Afterwards, **Case log** shows each request's timeline, and **Admin** shows the configuration, index, database and prompts.

## 3. PROD (no AI)

The catalog already holds one frozen report, `top_customers_by_aum` (parameters `as_of`, `min_aum`), so you can try PROD straight away. Reports you save from the studio appear next to it. Run either:

```
streamlit run src/ui/prod_app.py
python -m src.runtime.prod_runner list
python -m src.runtime.prod_runner run <report_id> --param as_of=2024-06-30 --param min_aum=5000000
```

To prove no AI is involved, set `RB__SETTINGS__ENVIRONMENT=prod`, `RB__LLM__ENABLED=false` and `OPENAI_API_KEY=` (empty) for that shell first.

## 4. Evaluation

```
python eval/run_eval.py                 # benchmark with and without RAG (~20 min, < $1)
python eval/run_eval.py --repeat 2      # twice per case, to see LLM variance
python eval/run_eval.py --mode rag --cases h1_revenue_by_segment_2024
```

Results are written to `eval/results/<date>_<label>.md`. To compare models, change the model in config: `RB__LLM__DEFAULTS__MODEL=<model> python eval/run_eval.py --label <model>`.

## 5. Investigating a case

```
python -m src.tools.case_report --list
python -m src.tools.case_report <request_id> --out case.md
```
