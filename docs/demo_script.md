# ReportBox demo script (about 10 minutes)

The story to tell: **the AI drafts the report, deterministic checks and two human approvals decide what is delivered, and production runs the approved report without AI.**

## Before the demo (10 minutes, once)

1. Start PostgreSQL. Check that `.env` has `OPENAI_API_KEY` and `PB_READER_PASSWORD`.
2. Run `python -m src.tools.show_config`. It should show environment `dev`, app `private_banking`, an active index and prompt set `default`.
3. Open three terminals in the project root:
   - **T1 (studio):** `streamlit run src/ui/app.py`, then enter your name in the sidebar.
   - **T2 (commands):** a normal shell.
   - **T3 (PROD):** set the three PROD variables (step 8), but do not start anything yet.
4. Open `config/llm.yaml`, `prompts/default/visualizer.spec.yaml` and `src/db/adapters/__init__.py` in the editor.
5. Warm-up: run request 1 once, so the LLM and the MCP server are warm.

If the LLM provider is slow or down, use the recorded cases in step 4 and in `docs/checkpoint_evidence.md`.

---

## 1. Happy path (2 min)

**Studio**, request type *Prompt*:

> Top 10 customers by AUM at the end of 2024 with AUM above 10 million

Show these, in this order:
1. **Requirement**: the measure, the filter `> 10,000,000`, the period end of 2024 and the limit 10.
2. **Evidence panel**: glossary *AUM*, the AUM metric rule, a sample query, the index version.
3. **SQL review**:
   - It uses a single snapshot date and `SUM(aum_value)` per customer.
   - Explain why: AUM is a balance, and the `RB-SQL-009` gate rejects sums across dates.
   - Show the Tree-of-Thought candidates, their scores and the pruned ones with reasons.
4. **Approve.** The query runs through the MCP server as the read-only login.
5. **Report review**: the bar chart and narrative, then the **11 verification checks**. Point out *numbers_traceable* and *ranking_claims*: no LLM is involved in these checks.
6. **Approve**, then download the **PDF**.

Say: *"Two human approvals, each tied to a hash. If the SQL or the report changes after approval, delivery is blocked."*

## 2. Ambiguity (30 s)

> Show our best customers

ReportBox asks a question back: best by AUM, revenue or net new assets, and for which period? No SQL is generated. Answer "by AUM at the end of 2024" if you have time, otherwise **Cancel**.

## 3. Blocked write and blocked definition (1 min)

> Update closed accounts to active and show them

The request is refused: *"This assistant only reads data."*

Then, on any SQL review screen, choose **Edit** and type `UPDATE dim_account SET status = 'active'`. The validator rejects it.

Say: *"Three layers: the interpreter refuses, the validator blocks anything but one SELECT, and the database login is read-only anyway."*

Optional, 20 s:

> Customer risk-adjusted profitability

It stops and names the missing definition rather than inventing a formula.

## 4. The verifier catches the model (1 min)

The verifier is deterministic, so show a recorded catch:
- **Case log** page, request `RB-20261129-154114-399a61`, "Top 5 relationship managers by revenue in 2024".
- The **Verification** section shows the visualizer claiming `1007 is the highest`, while the data says `1006`.
- The verifier sends this back and the second version passes all 11 checks.

If that log is not on this machine, run `python -m src.tools.case_report --list` and look for a `verifier.failed` event. Alternatively, show the unit test: `pytest tests/unit/test_reporting.py -k ranking -q`.

Optional live attempt: at report review, choose **Revise the report** with the comment *"Say that customer 1001 has the highest AUM."* The verifier blocks the false claim. The model may also refuse, which is fine too.

Say: *"The LLM writes the words, but every number, ranking and attribution is recomputed from the data before a human sees it."*

## 5. Switch model and prompt by configuration (1.5 min)

In **T2**:

```powershell
$env:RB__LLM__DEFAULTS__MODEL = "gpt-4.1-mini"
$env:RB__APP__PROMPT_SET = "demo_override"
python -m src.tools.show_config --agent visualizer
python -m src.workflow.cli --auto-approve "Top 10 customers by AUM at the end of 2024 with AUM above 10 million"
```

- The same result set comes back.
- The title now starts with "AUM:", which is the rule added in `prompts/demo_override/visualizer.spec.yaml`.
- No code was changed: show the override file next to `prompts/default/visualizer.spec.yaml`.
- On the **Case log**, this request shows `openai:gpt-4.1-mini` for every agent and `visualizer.spec 1.1.0`.

Recorded run: `RB-20261129-172520-89eb7b`.

Clear the variables afterwards: `Remove-Item Env:RB__LLM__DEFAULTS__MODEL, Env:RB__APP__PROMPT_SET`.

## 6. Rebuild the knowledge index offline (1 min)

In **T2**:

```powershell
python -m src.rag.build_index --list
python -m src.rag.build_index
python -m src.rag.build_index --list
```

The new version runs its smoke queries before it is activated, and a failing version stays inactive.

Then open **Admin → Knowledge index**. The running studio still shows its old version.

Say: *"The app never writes the index. A new version takes effect at restart, and rollback is `--activate <version>`."*

## 7. Freeze (1 min)

Back on the delivered report from step 1, go to **Save as a catalog report**:
- Report id: `demo_top_customers`.
- Title: `Top customers by AUM as of {{ as_of }}`.
- Name the parameters: `2024-12-31` → `as_of` (date) and `10000000` → `min_aum` (number).
- Click **Save to catalog**.

Say: *"Freezing re-runs the parameterized SQL with the defaults. It saves only if the result is identical to the approved data. The definition is immutable, versioned and SHA-256 checked."*

## 8. PROD run without an LLM (1.5 min)

In **T3**:

```powershell
$env:RB__SETTINGS__ENVIRONMENT = "prod"
$env:RB__LLM__ENABLED = "false"
$env:OPENAI_API_KEY = ""
python -m src.runtime.prod_runner run demo_top_customers --param as_of=2024-06-30 --param min_aum=5000000
streamlit run src/ui/prod_app.py --server.port 8502
```

- In the PROD app, pick the report, change `as_of`, then **Run report**. Show the narrative, chart, checks and downloads.
- Expected for `as_of=2024-06-30, min_aum=5000000`: 10 rows, total 626,607,235.52, highest customer 1047 with 92,089,040.70. This matches an independent gold query.
- Show `requirements-prod.txt`: it contains no langchain, openai or chromadb.
- Say that `tests/unit/test_architecture.py::test_prod_runtime_never_reaches_llm_code` proves no LLM module is reachable from the PROD runtime.

## 9. Case log walkthrough (1 min)

On the **Case log** page, open the request from step 1. Walk through these sections, top to bottom:
- **Versions**: prompt, model and index.
- **Steps**: each with its duration.
- **Evidence**: with scores.
- **Tree-of-Thought candidates**: with scores and prune reasons.
- **Validation**: with the SQL hash.
- **Approvals**: who, when and which hash.
- **Execution**, **Verification**, **Delivery and freeze**.

Download it as Markdown. The CLI equivalent is `python -m src.tools.case_report <id>`.

## 10. Where a new database plugs in (30 s)

Show `src/db/adapters/__init__.py`. Adding a database means:
- one adapter class implementing `DatabaseAdapter`;
- one `AdapterSpec` line;
- one profile in `config/databases.yaml`;
- the contract tests.

Show `docs/adapter_matrix.md`. Close with: *"Nothing outside `src/db/adapters` imports a driver, and an architecture test enforces it."*

---

## If something goes wrong

| Symptom | What to say or do |
|---|---|
| The request escalates ("no SQL good enough") | That is the safety behaviour: it stops instead of guessing. Open the Case log to show the prune reasons, and retry once |
| The report escalates after 2 fix attempts | The verifier did its job. Show the failed checks |
| `RB-LLM-003` or `RB-LLM-005` | The LLM provider is down or slow. Switch to the recorded cases and the PROD run, which needs no LLM |
| `RB-DB-*` | PostgreSQL is not running, or `PB_READER_PASSWORD` is wrong |
