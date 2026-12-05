# ReportBox prompts: what each one does and where it runs

ReportBox has **six prompts**. Each one belongs to one LLM agent in the DEV/UAT authoring workflow.
**PROD sends no prompts at all.** It only runs frozen, approved report definitions, and `llm.enabled` must be `false` there.

## 1. Where the prompts live

```
C:\ReportBox\prompts\
├── default\                         <- base set, always loaded
│   ├── interpreter.parse.yaml       Agent A
│   ├── sql_generator.mapping.yaml   Agent B  (Tree-of-Thought stage 1)
│   ├── sql_generator.draft.yaml     Agent B  (Tree-of-Thought stage 2)
│   ├── sql_generator.repair.yaml    Agent B  (Tree-of-Thought repair)
│   ├── sql_judge.score.yaml         SQL judge (Tree-of-Thought soft score)
│   └── visualizer.spec.yaml         Agent C
└── demo_override\
    └── visualizer.spec.yaml         example override (adds one title rule)
```

| Setting | File | Meaning |
|---|---|---|
| `paths.prompts_dir: prompts` | `config/settings.yaml` | Root folder for the prompt files |
| `prompt_set: default` | `config/apps/private_banking.yaml` | Which set this app uses. Any file missing from the set comes from `default` |
| `agents.<name>` | `config/llm.yaml` | Provider, model and temperature for each agent that sends a prompt |

## 2. Architecture: where each prompt runs

```mermaid
flowchart TD
    U[User request<br/>prompt or document] --> I

    subgraph WF["Authoring workflow - src/workflow/graph.py"]
        I["interpret node<br/>Agent A<br/><b>interpreter.parse</b>"]
        I -->|write request| R[refuse]
        I -->|ambiguous| C[clarify - user answers] --> I
        I -->|undefined term| E[escalate]
        I --> G["ground node<br/>RAG retrieve + SQL context<br/>(no LLM)"]
        G --> T

        subgraph T["generate_sql - Tree-of-Thought (src/workflow/tot.py)"]
            M["propose_mappings<br/><b>sql_generator.mapping</b>"] --> D["draft_sql<br/><b>sql_generator.draft</b>"]
            D --> H["hard_check<br/>deterministic validator + EXPLAIN"]
            H -->|failed, once| RP["repair<br/><b>sql_generator.repair</b>"] --> H
            H --> S["soft_score<br/><b>sql_judge.score</b>"]
            S --> SEL[select best candidate]
        end

        SEL --> A1[approve_sql - human]
        A1 --> X[execute via MCP<br/>PII masked]
        X --> V["visualize node<br/>Agent C<br/><b>visualizer.spec</b>"]
        V --> VF["verify node<br/>Agent D - deterministic, no LLM"]
        VF -->|failed checks as feedback| V
        VF --> A2[approve_report - human] --> DL[deliver PDF / CSV / XLSX]
    end
```

### How a prompt is sent (same path for all six)

```
agent code (src/agents/*.py)
   └─ llm.structured_prompt("<prompt id>", <OutputSchema>, **variables)    src/llm/factory.py
         ├─ render_prompt()  -> loads the YAML, fills it with Jinja2, checks variables   src/llm/prompts.py
         ├─ sends the system and user messages to the model set for that agent in config/llm.yaml
         └─ parses the reply into the Pydantic contract named by output_schema       src/contracts.py
```

Every call is logged with `prompt_id`, `prompt_version` and `prompt_hash`. The versions of all six prompts are stored with each case (`RunMetadata.prompt_versions` in `graph.py`). They appear in the case log, in the frozen report definition and in the PDF metadata.

## 3. Prompt by prompt

### 3.1 `interpreter.parse`: Agent A, requirement interpreter

| | |
|---|---|
| **File** | `prompts/default/interpreter.parse.yaml` (v1.4.0) |
| **Called from** | `interpret()` in `src/agents/interpreter.py`, which runs in the `interpret` node of `src/workflow/graph.py` |
| **LLM profile** | `agents.interpreter` (defaults, temperature 0) |
| **Output schema** | `InterpretedRequest` |
| **Variables** | `app_name`, `request_text`, `clarifications`, `evidence`, `source` (`prompt` or `document`) |

**Purpose:** turns the business request into a structured requirement written in business terms, with no SQL. The requirement lists the measures, dimensions, filters and time scope, plus sort, limit and output, ambiguities, undefined terms and whether the user asked to change data.

**Inputs:** the user's text, earlier clarification answers, and RAG evidence (glossary, metric definitions and data model). Sample queries are deliberately left out of this evidence: in evaluation they made the model copy a sample's measures instead of the request's.

**BRD documents** (`source = document`, from v1.3.0): an extra block in the prompt tells the model how to read a business requirement document:
- Take the measures, dimensions, filters and period from the objective, scope, metrics, filters, layout and sample-table parts. The column headings of a mock-up table are the dimensions and measures.
- Ignore background, stakeholders, sign-off, schedule and access parts, and don't ask questions about them.
- Exclusions become filters.
- Several views of the same data are one report.
- If the document asks for separate reports, build the first and ask which comes next.

For a document, the `interpret` node searches the knowledge base part by part (`document_queries` / `search_document`, at most 8 parts of 1,500 characters) and keeps more evidence (`top_k × 3`).

**Code after the LLM reply** (rules the prompt cannot override):
- A regex for SQL-like write phrasing forces `is_write_request = true`. It matches SQL grammar only, so BRD prose such as "grant access to the RM team" or "users must not delete from the extract" is not refused.
- Questions that were already answered are dropped.
- `output` (the chart preference) is kept only if the user named a chart type. In a document, only the model's reading of the layout counts, not a chart word found in prose (for example "line of business").

**Decides the next step:** `refuse` for a write request, `escalate` for an undefined term, `clarify` for an ambiguity, otherwise `ground`.

---

### 3.2 `sql_generator.mapping`: Tree-of-Thought stage 1, schema mapping

| | |
|---|---|
| **File** | `prompts/default/sql_generator.mapping.yaml` (v1.0.0) |
| **Called from** | `SQLGeneratorAgent.propose_mappings()` in `src/agents/sql_generator.py`, which runs in the `propose_mappings` node of `src/workflow/tot.py` |
| **LLM profile** | `agents.sql_generator` (temperature 0.4, for some variety) |
| **Output schema** | `MappingProposals` |
| **Variables** | `app_name`, `dialect`, `requirement`, `context`, `feedback`, `k` |

**Purpose:** proposes up to `k` different ways to map each business term (measure, dimension, filter) to `schema.table.column`. `k` is `tot.mapping_beam`, which is 3. Each mapping comes with a rationale that cites evidence ids.

**Code after the LLM reply:** any mapping whose target is not in the SQL context is pruned.

---

### 3.3 `sql_generator.draft`: Tree-of-Thought stage 2, SQL drafts

| | |
|---|---|
| **File** | `prompts/default/sql_generator.draft.yaml` (v1.4.0) |
| **Called from** | `SQLGeneratorAgent.draft()`, which runs in the `draft_sql` node of `tot.py`, once per surviving mapping |
| **LLM profile** | `agents.sql_generator` |
| **Output schema** | `SQLDrafts` |
| **Variables** | `app_name`, `dialect`, `requirement`, `mapping`, `context`, `feedback`, `n` |

**Purpose:** writes up to `n` read-only `SELECT` drafts for one mapping. `n` is `tot.drafts_per_mapping`, which is 2.

**Domain rules in this prompt:**
- Balances (AUM) and flows (revenue, NNA) are aggregated differently.
- The SQL must aggregate at the grain the requirement asks for.
- A condition on a total goes in `HAVING`, not `WHERE`.
- Dates are filtered on real date columns.
- An approved sample query may be reused only when it has the same measures and grouping.

**`feedback`** carries the reviewer's reason when a human rejected earlier SQL at `approve_sql`.

**Code after the LLM reply (`hard_check`):** a deterministic validator checks parsing, read-only access, allowed tables and columns, and policy. The database runs `EXPLAIN`. Further checks cover missing period values (RB-SQL-011) and mapped columns the SQL ignores (RB-SQL-010).

---

### 3.4 `sql_generator.repair`: Tree-of-Thought repair

| | |
|---|---|
| **File** | `prompts/default/sql_generator.repair.yaml` (v1.3.0) |
| **Called from** | `SQLGeneratorAgent.repair()`, which runs in the `repair` node of `tot.py` |
| **LLM profile** | `agents.sql_generator` |
| **Output schema** | `SQLDraft` |
| **Variables** | `dialect`, `requirement`, `context`, `sql`, `errors` |

**Purpose:** fixes a draft that failed `hard_check`. The model gets the failed SQL and the validation errors. Repair runs **once** per search, and only when `tot.max_depth >= 5`. The repaired SQL goes through `hard_check` again. If the model cannot fix the SQL, it returns it unchanged and explains why.

---

### 3.5 `sql_judge.score`: Tree-of-Thought soft score

| | |
|---|---|
| **File** | `prompts/default/sql_judge.score.yaml` (v1.2.0) |
| **Called from** | `SQLGeneratorAgent.score()`, which runs in the `soft_score` node of `tot.py` |
| **LLM profile** | `agents.sql_judge` (temperature 0; it can be a different model from the generator) |
| **Output schema** | `JudgeScores` |
| **Variables** | `requirement`, `context`, `candidates` |

**Purpose:** gives each candidate that passed validation a *semantic fit* score from 0 to 1. The question is whether the SQL answers exactly what was asked. This score is one of three parts of the total:

```
total = 0.5 × semantic (this prompt) + 0.3 × evidence coverage + 0.2 × simplicity     (settings.tot.weights)
```

The best candidate must reach `tot.min_score` (0.6). Otherwise the case escalates. A score can never override a failed hard check. The judge runs only when `tot.max_depth >= 4`; otherwise semantic is fixed at 0.5.

---

### 3.6 `visualizer.spec`: Agent C, charts and narrative

| | |
|---|---|
| **File** | `prompts/default/visualizer.spec.yaml` (v1.2.0); override in `prompts/demo_override/` (v1.3.0) |
| **Called from** | `visualize()` in `src/agents/visualizer.py`, which runs in the `visualize` node of `graph.py` |
| **LLM profile** | `agents.visualizer` |
| **Output schema** | `VisualizerOutput`, converted to a `ReportSpec` |
| **Variables** | `app_name`, `requirement`, `columns`, `facts`, `rows`, `row_count`, `preferred_chart`, `max_insights`, `max_extra_charts`, `feedback` |

**Purpose:** chooses the charts and writes the title, summary and insights for the executed, PII-masked result.
- **Main chart** (`chart`): answers the request as asked.
- **Additional charts** (`additional_charts`, from v1.1.0): when the data has more than one dimension or measure, up to `max_extra_charts` further views of the same rows, most important for the business first. Examples: the same measure by another category, a second measure, a share of the whole as a pie, a trend as a line, or a split with a series column. An empty list when the data has only one useful view.

**Chart types** (from v1.2.0): the prompt lists 25 types with the fields each one needs. The verifier checks these field rules; see `chart_shape_problems()` in `src/reporting/verify.py`.

| Family | Types | Fields beyond x / y |
|---|---|---|
| Comparison | `bar`, `hbar`, `grouped_bar`, `stacked_bar`, `stacked_bar_100`, `bullet` (y = actual, target), `combo` (y = bar measure, then line measures) | `series` for grouped and stacked bars |
| Trends over time | `line`, `area`, `stacked_area`, `waterfall` (adds the total bar), `gantt` | `start`, `end` for gantt (y is empty) |
| Composition | `pie`, `donut`, `treemap` (series = optional parent), `sunburst` (series = parent ring) | no negative values |
| Distribution | `histogram` (y = the column, x empty), `box` (x = group) | `bins` for histogram; aggregation is always `none` |
| Relationships, flows, geography | `scatter`, `bubble` (y = value, size), `heatmap` (series = grid rows), `funnel`, `sankey` (series = source, x = target), `map` | `lat`, `lon` for a dot map; otherwise x is a country or region name |
| Other | `kpi`, `table` | |

Maps are dot or bubble maps placed at country or region centroids (`src/reporting/geo.py`) or at the `lat` and `lon` columns. Filled (choropleth) areas would need boundary data, which the product does not ship.

The interpreter (v1.4.0) recognises the same type names when the requester asks for one, for example "stacked bar", "heatmap" or "box plot".

`max_extra_charts` is `visualizer.max_charts - 1` (`config/settings.yaml`, default 4 charts in total; set it to 1 for the old single-chart behaviour).

**Inputs:**
- Facts computed from **all** rows: sums, averages, min and max with their entity.
- A sample of rows (`visualizer.sample_rows` = 50).
- The user's preferred chart, if they named one.

**Grounding rules:**
- Quote only numbers that appear in the facts or the data.
- List every quoted number in `claimed_values`.
- Give no causes and no forecasts.
- Refer to masked PII exactly as it appears.

**Code after the LLM reply:**
- `repair_chart()` moves a category column the model put in `y` to `series`, and puts the measure in `y`. This was seen live, for a heatmap.
- `default_chart()` swaps an unneeded table for a bar or line chart.
- `select_extra_charts()` drops extra charts that are tables or repeat an earlier chart, and keeps at most `max_extra_charts`.
- Insights are cut to `max_insights`.
- `render_charts()` draws every chart (`chart_v1.png`, `chart_v1_2.png`, ...). A chart that doesn't fit the data is skipped and doesn't stop the others.
- **Agent D** (`verify` node, deterministic) then checks every number and the plotted values of every chart. The checks for an extra chart carry its number, for example `chart_values [chart 2]`. If a check fails, its messages go back as `feedback` and this prompt runs again, up to `workflow.max_fix_loops` (2) times.

**Where the charts appear:** the report review and delivered pages in the studio, the CLI, the PDF (one image per chart), and PROD. Freezing stores the extra charts in the report definition (`extra_charts`), and every PROD run draws and verifies them again.

**The override:** `demo_override` differs from `default` in one rule. The title must start with the main measure, for example "AUM: ...". It shows how one app can change a single prompt without touching the others.

## 4. Summary table

| Prompt id | Agent / stage | Code entry point | Workflow node | Output contract | Runs per request |
|---|---|---|---|---|---|
| `interpreter.parse` | Agent A | `agents/interpreter.py` `interpret()` | `interpret` | `InterpretedRequest` | 1, plus 1 per clarification round |
| `sql_generator.mapping` | Agent B, ToT stage 1 | `agents/sql_generator.py` `propose_mappings()` | `generate_sql`, then `propose_mappings` | `MappingProposals` | 1 per SQL search |
| `sql_generator.draft` | Agent B, ToT stage 2 | `draft()` | `generate_sql`, then `draft_sql` | `SQLDrafts` | 1 per mapping (≤ 3) |
| `sql_generator.repair` | Agent B, ToT repair | `repair()` | `generate_sql`, then `repair` | `SQLDraft` | only for failed drafts, one round |
| `sql_judge.score` | SQL judge | `score()` | `generate_sql`, then `soft_score` | `JudgeScores` | 1 per SQL search |
| `visualizer.spec` | Agent C | `agents/visualizer.py` `visualize()` | `visualize` | `VisualizerOutput` (main chart + additional charts) | 1, plus 1 per verification fix loop |

A new SQL search (mapping, draft, repair and judge again) starts each time the reviewer rejects the SQL. The `feedback` variable carries the reason. This can happen up to `workflow.max_sql_rejections` times.

**Not covered by prompts:** RAG retrieval and context building (`ground`), SQL validation, execution, Agent D verification and delivery are all deterministic code. Changing a prompt does not affect them.

## 5. How to change a prompt safely

1. **Choose where to edit.**
   - Edit `prompts/default/<id>.yaml` to change the prompt for every app.
   - For one app only, create `prompts/<your_set>/<id>.yaml` and set `prompt_set: <your_set>` in `config/apps/<app>.yaml`.
2. **Raise `version:`** (for example 1.2.0 → 1.3.0). The version and hash are recorded in every case, so you can trace which prompt produced which report.
3. **Keep these intact:**
   - `id:` must equal the file name.
   - Every `{{ variable }}` you use must be listed in `variables:`. The loader rejects the file otherwise.
   - `output_schema` must name a model in `src/contracts.py`.
4. **Code changes:** you only touch Python if you add a new variable. The agent function that calls `structured_prompt(...)` must then pass it in.
5. **Check:**
   - `pytest tests/unit/test_prompts.py`: the files still load.
   - `python -m src.tools.show_config`: lists the active prompt versions.
   - `eval/run_eval.py`: measures quality before and after the change.
