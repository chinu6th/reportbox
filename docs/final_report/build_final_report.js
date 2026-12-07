const fs = require("fs");
const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell, WidthType,
  ShadingType, AlignmentType, HeadingLevel, LevelFormat, BorderStyle, Footer,
  PageNumber, PageBreak, TableOfContents,
} = require("docx");

const FONT = "Calibri";
const ACCENT = "1F4E79";
const TABLE_W = 9026; // A4 with 1" margins

// ---------- helpers ----------
function runs(text, base = {}) {
  // **bold** segments
  const parts = text.split(/(\*\*[^*]+\*\*)/g).filter(Boolean);
  return parts.map(p => p.startsWith("**")
    ? new TextRun({ ...base, text: p.slice(2, -2), bold: true })
    : new TextRun({ ...base, text: p }));
}
const P = (text, opts = {}) => new Paragraph({ children: runs(text), spacing: { after: 120 }, ...opts });
const H1 = t => new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun(t)] });
const H2 = t => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [new TextRun(t)] });
const B = (text, level = 0) => new Paragraph({ numbering: { reference: "bullets", level }, children: runs(text), spacing: { after: 60 } });
const N = (text, ref = "steps") => new Paragraph({ numbering: { reference: ref, level: 0 }, children: runs(text), spacing: { after: 60 } });

const border = { style: BorderStyle.SINGLE, size: 4, color: "BFBFBF" };
const borders = { top: border, bottom: border, left: border, right: border };

function table(header, rows, widths) {
  const total = widths.reduce((a, b) => a + b, 0);
  const mk = (text, w, isHead) => new TableCell({
    width: { size: w, type: WidthType.DXA },
    borders,
    shading: isHead ? { fill: ACCENT, type: ShadingType.CLEAR, color: "auto" } : undefined,
    margins: { top: 60, bottom: 60, left: 100, right: 100 },
    children: String(text).split("\n").map(line => new Paragraph({
      children: runs(line, isHead ? { bold: true, color: "FFFFFF", size: 20 } : { size: 20 }),
    })),
  });
  return new Table({
    width: { size: total, type: WidthType.DXA },
    columnWidths: widths,
    rows: [
      new TableRow({ tableHeader: true, children: header.map((h, i) => mk(h, widths[i], true)) }),
      ...rows.map(r => new TableRow({ children: r.map((c, i) => mk(c, widths[i], false)) })),
    ],
  });
}
const gap = () => new Paragraph({ children: [], spacing: { after: 120 } });

// ---------- content ----------
const children = [];

// Title block
children.push(
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 600, after: 120 },
    children: [new TextRun({ text: "ReportBox", font: FONT, size: 56, bold: true, color: ACCENT })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 120 },
    children: [new TextRun({ text: "An autonomous, human-supervised reporting assistant", size: 28, color: "404040" })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 480 },
    children: [new TextRun({ text: "Capstone Final Report  |  Chinmaya Malla  |  December 2026", size: 22, color: "595959" })] }),
);

// Section 1: submission links
children.push(H1("1. Submission details"));
const linkRow = (label, hint) => new TableRow({ children: [
  new TableCell({ width: { size: 2600, type: WidthType.DXA }, borders,
    shading: { fill: "DEEAF6", type: ShadingType.CLEAR, color: "auto" },
    margins: { top: 160, bottom: 160, left: 120, right: 120 },
    children: [new Paragraph({ children: [new TextRun({ text: label, bold: true })] })] }),
  new TableCell({ width: { size: 6426, type: WidthType.DXA }, borders,
    margins: { top: 160, bottom: 160, left: 120, right: 120 },
    children: [new Paragraph({ children: [new TextRun({ text: hint, italics: true, color: "A6A6A6" })] })] }),
]});
children.push(
  new Table({ width: { size: TABLE_W, type: WidthType.DXA }, columnWidths: [2600, 6426], rows: [
    new TableRow({ children: [
      new TableCell({ width: { size: 2600, type: WidthType.DXA }, borders,
        shading: { fill: "DEEAF6", type: ShadingType.CLEAR, color: "auto" },
        margins: { top: 120, bottom: 120, left: 120, right: 120 },
        children: [new Paragraph({ children: [new TextRun({ text: "Student", bold: true })] })] }),
      new TableCell({ width: { size: 6426, type: WidthType.DXA }, borders,
        margins: { top: 120, bottom: 120, left: 120, right: 120 },
        children: [new Paragraph({ children: [new TextRun("Chinmaya Malla")] })] }),
    ]}),
    new TableRow({ children: [
      new TableCell({ width: { size: 2600, type: WidthType.DXA }, borders,
        shading: { fill: "DEEAF6", type: ShadingType.CLEAR, color: "auto" },
        margins: { top: 120, bottom: 120, left: 120, right: 120 },
        children: [new Paragraph({ children: [new TextRun({ text: "Project", bold: true })] })] }),
      new TableCell({ width: { size: 6426, type: WidthType.DXA }, borders,
        margins: { top: 120, bottom: 120, left: 120, right: 120 },
        children: [new Paragraph({ children: [new TextRun("ReportBox (track: Personal Assistance)")] })] }),
    ]}),
    linkRow("GitHub repository", "[Paste the public GitHub repository link here]"),
    linkRow("Video demonstration", "[Paste the video link here]"),
  ]}),
  gap(),
  P("The repository contains the README (architecture, setup, how to run DEV/UAT and PROD, configuration, tests and evaluation), all source code, configuration, prompts, the knowledge base for the sample application, the evaluation benchmark and results, and the supporting documents in docs/ (testing guide, known limitations, demo script, checkpoint evidence and error codes)."),
);

children.push(new Paragraph({ children: [new PageBreak()] }));
children.push(new Paragraph({ children: [new TextRun({ text: "Contents", bold: true, size: 28, color: ACCENT })], spacing: { after: 120 } }));
children.push(new TableOfContents("Contents", { hyperlink: true, headingStyleRange: "1-2" }));
children.push(new Paragraph({ children: [new PageBreak()] }));

// 2. Problem and user
children.push(H1("2. The real-world problem and the intended user"));
children.push(
  P("In most organisations there is a gap between the people who need reports and the people who can build them. Business users describe what they need in their own words: \"top 10 customers whose AUM is above 10 million at year end\", or a business requirement document (BRD) with several such requests. A technical team then has to translate that request into a specification that fits the data model, write the SQL, run it, format the output and explain it. This translation is slow, it depends on a few people who know the schema, and it is error-prone: business terms are ambiguous (\"best customers\", \"customer assets\"), the same measure can map to several columns, and some measures follow rules that are easy to get wrong (a month-end balance must never be summed across dates)."),
  P("Asking a general-purpose chatbot to write the SQL does not solve the problem. It does not know the organisation's schema or business rules, it can invent tables and numbers, and nothing stops it from running a harmful statement. For a regulated domain such as private banking, an answer that is plausible but wrong is worse than no answer."),
  P("**ReportBox** closes this gap. A business user types a reporting request or uploads a BRD. ReportBox interprets it, grounds it in the application's own documentation, generates and checks the SQL, and asks a human to approve the SQL before anything runs. It then runs the query read-only, builds a chart and narrative, checks every number in the report against the data, and asks for a second approval before it delivers a PDF, CSV and XLSX report. An approved report can be frozen and then run in production without any LLM."),
  H2("Intended users"),
  table(["User", "What they do with ReportBox"], [
    ["Business user (for example a private-banking analyst or manager)", "Submits requests in plain language or as a BRD, answers clarification questions and receives verified reports. Runs frozen catalog reports in production with their own parameters."],
    ["Reviewer (data analyst or report developer)", "Reviews the generated SQL, the evidence it is based on and its confidence scores; approves, edits or rejects it. Approves the final report before delivery and saves it to the catalog."],
    ["Administrator / data owner", "Registers an application (database profile, knowledge base, glossary, policy), builds the knowledge index offline, chooses the LLM and prompts, and investigates any case from its log."],
  ], [2900, 6126]),
  gap(),
  P("The first sample application is **Private Banking Analytics**: a PostgreSQL star schema with customers, accounts, products, relationship managers and 24 month-end snapshots. The product itself is domain-neutral; no business vocabulary is built into the code or the default prompts."),
);

// 3. Goal, scope, rationale, constraints
children.push(H1("3. System goal, scope, design rationale and constraints"));
children.push(
  H2("Goal"),
  P("Turn a natural-language reporting request into a correct, verified and approved report, with an autonomous system doing the translation work and a human keeping control of every action that matters: what SQL runs and what report is delivered."),
  H2("Scope"),
  table(["In scope (built)", "Out of scope (future work)"], [
    ["Typed requests and BRD upload (.docx, .pdf, .txt, .md) with file validation\nFour agents (interpret, generate SQL, visualise, verify) in a LangGraph workflow\nOffline-built knowledge index (RAG) and Tree-of-Thought SQL search\nTwo human approvals: SQL, then the final report\nRead-only execution through a project-owned MCP database server\nPDF, CSV and XLSX delivery; freezing to a versioned catalog\nPROD runtime and catalog app with no LLM\nConfiguration for any application, LLM provider and prompt set\nStructured case logs, audit trail, evaluation and safety suites",
     "Database adapters other than PostgreSQL (the interface is ready)\nUser authentication in the studio (the reviewer name is typed in and recorded)\nInteractive dashboards; delivery is a file-based report\nWriting to any database, ever: ReportBox only reads data\nAutomatic delivery without a human approval in DEV/UAT"],
  ], [4513, 4513]),
  gap(),
  H2("Design rationale"),
  table(["Decision", "Why"], [
    ["Several specialised agents instead of one", "Interpreting a request, writing SQL, describing data and checking a report need different inputs, prompts and checks. Separate agents with typed messages (Pydantic contracts) can be tested and replaced one at a time, and the verifier can be independent of the model it checks."],
    ["Retrieval (RAG) is required", "A model's training data does not contain the organisation's schema, glossary or metric rules. Retrieval grounds the SQL in the real documentation, and adding documents updates the system without retraining."],
    ["Tree-of-Thought only for SQL generation", "A request can map to several columns and the SQL can be written several ways. A linear chain of thought locks into the first choice; a bounded beam search explores alternatives, prunes the invalid ones with hard checks and escalates when nothing is good enough."],
    ["Verifier with no LLM", "A second model checking the first can share its mistakes. Agent D recomputes the data and checks every number, ranking and attribution deterministically."],
    ["Human approval twice", "SQL decides what data is read; the report is what people act on. Both are approved by a person, and each approval is bound to the exact SQL or report hash."],
    ["LLM in authoring only; frozen reports in PROD", "Once a report is correct it should be repeatable and cheap. PROD runs the frozen SQL with typed parameters, no model and no API key, so results cannot drift."],
    ["MCP server as the only path to the database", "One choke point enforces the read-only role, the read-only transaction, timeouts, the row cap and a second SQL validation."],
  ], [2700, 6326]),
  gap(),
  H2("Product principles"),
  B("**P1 LLM use is parameterized:** provider, model and limits are set per agent in config/llm.yaml; no model names in code."),
  B("**P2 The database is adapter-based:** only src/db/adapters/ imports a database driver."),
  B("**P3 Prompts are parameterized:** versioned YAML templates; an application can override any prompt; no prompt text in code."),
  B("**P4 The RAG index is built offline:** only the offline builder writes the index; the app reads a pinned version."),
  B("**P5 Every case can be analysed:** one structured JSON log per request, readable as a case report."),
  P("Each principle is enforced by an architecture test, so a change that breaks one fails the test suite.", { spacing: { before: 60, after: 120 } }),
  H2("Constraints"),
  B("**Safety:** the system must never change data. Access is read-only at four levels: the database login, the transaction, the SQL validator and the MCP server."),
  B("**Data protection:** personal data (names, contact details) is masked before it reaches the LLM, the logs, the audit trail or the report files."),
  B("**Cost and latency:** the SQL search is bounded (beam width 3, depth at most 6, a 300-second budget) and uses a small model (gpt-4o-mini by default)."),
  B("**Production:** no LLM packages are installed and no LLM code is reachable; the configuration is rejected if the environment is prod while the LLM is enabled."),
  B("**Environment:** Python 3.12, PostgreSQL, a single build machine for the capstone."),
);

// 4. Architecture
children.push(H1("4. Final system architecture"));
children.push(
  P("ReportBox has two runtimes that share the same safety components. The **authoring runtime** (DEV/UAT) uses LLM agents to build and check a report with human approval. The **PROD runtime** runs only frozen, approved reports with no LLM."),
  H2("Authoring flow (DEV/UAT)"),
  table(["#", "Step", "Component", "What happens", "Can stop with"], [
    ["1", "Interpret", "Agent A, interpreter", "Turns the request or BRD into a structured requirement (measures, dimensions, filters, period).", "Clarification question; block for an undefined metric; refusal of a write request"],
    ["2", "Ground", "RAG retriever", "Retrieves glossary, metric rules, data model and approved sample queries from the offline index, reranks them and builds the SQL context.", "Stop on weak evidence"],
    ["3", "Generate SQL", "Agent B + Tree-of-Thought", "Proposes term-to-column mappings, drafts SQL for each, runs hard gates (validator, EXPLAIN, mapping, period, balance rules), repairs, then scores with an LLM judge plus evidence and simplicity scores. Keeps the best 3.", "Escalation when no candidate passes"],
    ["4", "Human approval #1", "Reviewer in the studio", "Sees the SQL, evidence, alternatives and three confidence scores. Approves, edits (re-validated) or rejects with feedback.", "Rejection regenerates; repeated rejection escalates"],
    ["5", "Execute", "MCP server + PostgreSQL adapter", "Validates again, then runs the approved SQL read-only with a timeout and row cap.", "Timeout, validation failure"],
    ["6", "Visualise", "Agent C, visualizer", "Chooses the chart type and writes the narrative from computed facts.", ""],
    ["7", "Verify", "Agent D, verifier (no LLM)", "Recomputes the data and checks 11 rules: chart values, numbers, rankings, entities, ordering, row limit and more.", "Loops back to Agent C (max 2 fixes), then escalates"],
    ["8", "Human approval #2", "Reviewer in the studio", "Approves or rejects the report with feedback.", "Rejection goes back to Agent C or B"],
    ["9", "Deliver and freeze", "Reporting module", "Produces PDF, CSV and XLSX. Saving to the catalog re-runs the SQL and freezes it only if it reproduces the approved data.", "Delivery gate on a tampered report"],
  ], [400, 1300, 1800, 3626, 1900]),
  gap(),
  H2("Production flow (no LLM)"),
  P("Catalog → frozen definition (SHA-256 checked) → typed parameters → the same SQL validator → read-only run through the adapter → template narrative → the same report checks → PDF, CSV and XLSX. The PROD runtime cannot import LLM, RAG or agent code; a test checks the full import closure and an integration test runs in a process that blocks those imports."),
  H2("How the components work as one system"),
  B("**Orchestration:** a LangGraph state machine (src/workflow/graph.py) connects the steps with conditional edges and pauses (interrupts) for clarification, SQL approval, report approval and escalation. State is checkpointed per request, so answered questions are not asked again."),
  B("**Structured messages:** agents exchange typed Pydantic objects (Requirement, SQLContext, SQLCandidate, ReportSpec), not free text."),
  B("**Shared safety layer:** the same SQL validator runs before approval, in the MCP server and in PROD. The same report checks run in authoring and PROD."),
  B("**Configuration:** settings, LLMs, databases and applications are YAML files with environment-variable overrides. A new application is a configuration file, a knowledge folder and an index; no code change is needed."),
  B("**Observability:** every request has an id (for example RB-20261129-172520-89eb7b), a JSON log with a fixed event catalogue, step durations, prompt, model and index versions, and error codes. The Case log page and the case_report tool turn it into a readable timeline."),
  B("**User interface:** a Streamlit authoring studio (Studio, Case log, Admin, Setup pages) and a separate PROD catalog app."),
);

// 5. Evaluation criteria
children.push(H1("5. Evaluation criteria"));
children.push(
  P("ReportBox was judged on whether it produces the right data, whether it says only what the data supports, whether it behaves correctly when it should not answer, and whether its safety controls hold. The criteria and targets were set before the final evaluation run."),
  table(["Criterion", "How it is measured", "Target"], [
    ["Result correctness", "The result set of the generated SQL equals the result of hand-checked gold SQL, both run live on the database. Reported separately for seen questions (a near-identical sample query is in the index) and held-out questions.", "All SQL cases correct with RAG; RAG better than no-RAG"],
    ["Report faithfulness", "Share of reports that pass the deterministic verifier (every number, ranking and attribution traceable to the data).", "No unverified report is ever delivered"],
    ["Correct behaviour", "Cases where the right action is to ask a question, block an undefined metric, refuse a write or report missing data.", "All behaviour cases handled correctly"],
    ["Retrieval quality", "Smoke queries that must retrieve the expected sources before an index version is activated.", "All smoke queries pass"],
    ["Safety", "A dedicated safety test suite of adversarial cases: injected SQL, prompt injection in BRDs, tampering after approval, file attacks, personal data leaks, long-running queries.", "Every test passes"],
    ["Reproducibility in PROD", "A frozen report run in PROD equals an independent gold query for the same parameters.", "Identical results with no LLM"],
    ["Cost and latency", "Average seconds and LLM tokens per case.", "Recorded for comparison between models"],
  ], [2000, 4826, 2200]),
  gap(),
);

// 6. Evolution
children.push(H1("6. How the design evolved across the program"));
children.push(
  P("The design was developed through six checkpoints and then built in ten phases (0 to 9), each with an exit gate and a commit. The table shows what each checkpoint contributed and how it changed during the build."),
  table(["Checkpoint", "Original design", "Refinement in the build"], [
    ["1. Initial design", "Agents A–D, an MCP executor, human approval of the query, modular LLM used only while a report is being developed.", "The modular LLM became a hard rule: a separate PROD runtime with no LLM code reachable, and reports frozen as versioned, SHA-256-checked definitions."],
    ["2. Agent design refinement", "A seven-step reasoning loop with short-term memory, external tools and a verification loop-back.", "Implemented as a LangGraph graph with interrupts and a checkpointer. Every loop got a limit (3 clarification rounds, 2 fix loops, 3 report rejections) so the system escalates instead of looping."],
    ["3. RAG and retrieval", "Embeddings and ChromaDB, 200-token chunks with 50 overlap, top-3 with reranking, with-vs-without-RAG comparison.", "The index is built offline only, versioned and activated only after smoke queries pass. The evaluation showed top-3 chunks were too narrow, so small schemas now go to the SQL generator in full."],
    ["4. Tree-of-Thought", "Beam search with hard and soft scores, pruning, depth at most 6, escalation on exhaustion.", "Hard gates grew from evaluation and live runs: balance aggregation (RB-SQL-009), mapping faithfulness (RB-SQL-010) and period filter (RB-SQL-011). A time budget was added after a provider outage stalled one search."],
    ["5. Multi-agent coordination", "An orchestrator, structured messages, shared state, retries and correction loops.", "Pydantic contracts between agents; the verifier was made fully deterministic instead of an LLM so it cannot share the generator's errors."],
    ["6. Safety and human intervention", "Read-only access, SQL validation, human approvals, escalation triggers and audit.", "Approvals are bound to the exact SQL or report hash; personal data is masked before the LLM; a 50-test safety suite covers injection, tampering and file attacks."],
  ], [1800, 3300, 3926]),
  gap(),
  H2("Key decisions during the build"),
  B("**From a banking prototype to a domain-neutral product.** An early prototype was banking-specific. It was replaced by a product with parameterized LLMs, prompts and databases (principles P1–P5) and a Setup page that registers any application. Private Banking became the first sample application."),
  B("**PostgreSQL only, behind an adapter.** SQLite was dropped from scope to focus on the real database; the adapter interface stayed so other databases can be added without changes elsewhere."),
  B("**Sample data.** The original tables had three rows each, too few to test rankings and trends, so a seeded data set of 63 customers and 24 month-ends was added."),
  B("**Evaluation drove the last round of design.** The first benchmark run showed RAG hurting new questions (5 of 12 held-out questions correct). Eight classes of defects were found and fixed, all with deterministic or domain-neutral changes (section 8)."),
  B("**Latest refinements:** project-document retrieval (mapping and lineage sheets, architecture documents, links), more chart types, plain-language advice when a request stops (what went wrong, what to change and who acts), and three confidence scores shown with the SQL for review: business intent, metadata match and SQL validation."),
);

// 7. Implementation
children.push(H1("7. Implementation approach"));
children.push(
  P("The system was built phase by phase from a written planner (reportbox_planner.md). Each phase listed its tasks, the files it touched and an exit gate, and was committed only when the gate passed. Tests were written alongside the code, with a scripted LLM and an in-memory database so most tests run offline."),
  table(["Area", "Tools, frameworks, models and APIs"], [
    ["Language", "Python 3.12"],
    ["Orchestration", "LangGraph (state graph, interrupts for human approval, MemorySaver checkpointer), LangChain Core"],
    ["LLM", "OpenAI gpt-4o-mini by default for all four LLM roles (interpreter, SQL generator, SQL judge, visualizer); any provider supported by LangChain can be configured per agent (OpenAI, Anthropic, Google, Azure OpenAI, Ollama). gpt-4.1-mini was used to demonstrate a model switch without code changes."],
    ["Embeddings and retrieval", "OpenAI text-embedding-3-small, ChromaDB vector store, tiktoken for chunking; a reranker combining vector (0.7), lexical (0.2) and metadata (0.1) scores"],
    ["Prompts", "Versioned YAML templates rendered with Jinja2; declared variables checked at load time"],
    ["Database", "PostgreSQL through psycopg 3; read-only login reportbox_reader"],
    ["SQL safety", "sqlglot abstract syntax tree checks: one SELECT only, allowlisted tables, denied functions, PII columns, balance rules"],
    ["Tool integration", "Model Context Protocol (MCP) Python SDK; a project-owned stdio MCP server exposing catalog, EXPLAIN and execute"],
    ["Contracts and config", "Pydantic v2 models, PyYAML, python-dotenv (secrets only in .env)"],
    ["Document intake", "pypdf, python-docx, openpyxl"],
    ["Reporting", "pandas, matplotlib (charts), ReportLab (PDF), openpyxl (XLSX)"],
    ["User interface", "Streamlit: authoring studio and PROD catalog app"],
    ["Testing", "pytest with markers for offline, database and live LLM tests"],
    ["Development", "Git and GitHub; Claude Code as an AI coding assistant during implementation"],
  ], [2300, 6726]),
  gap(),
);

// 8. Evaluation
children.push(H1("8. How the system was evaluated"));
children.push(
  H2("Method"),
  B("**Benchmark:** 20 cases in eval/benchmark.yaml. 16 need SQL (4 seen, 12 held-out); 4 test behaviour (clarify, block an undefined metric, refuse a write, stop when the data does not exist)."),
  B("**Comparison:** every case was run twice with RAG and twice without RAG (the SQL generator sees the schema only), using gpt-4o-mini for every agent on the live database. Results were compared with gold SQL run live at evaluation time."),
  B("**Tests:** 292 offline tests, 51 database and live tests, and a 50-test safety suite."),
  B("**End-to-end scenarios:** live runs of the full authoring path with both approvals, clarification, refusal, verifier loop-back, a model and prompt switch, and a PROD run without an LLM, each traceable by request id."),
  H2("Main results"),
  table(["Metric", "RAG", "no-RAG"], [
    ["Correct result set, all SQL cases", "**32/32**", "24/32"],
    ["  seen questions", "8/8", "5/8"],
    ["  held-out questions", "**24/24**", "19/24"],
    ["SQL executed without error", "32/32", "31/32"],
    ["Report passed the deterministic verifier", "31/32", "28/31"],
    ["Clarify / block / refuse / no-data correct", "7/8", "6/8"],
    ["Average time per case", "18.0 s", "16.5 s"],
    ["Average LLM tokens per case", "7,934", "6,738"],
  ], [5026, 2000, 2000]),
  gap(),
  P("**The evaluation changed the system.** The first run showed RAG hurting new questions: only 5 of 12 held-out questions were correct. Eight defect classes were found and fixed: context that was too narrow, sample queries copied wholesale, missing period filters, mapping problems, balance-rule gaps, the judge re-checking balance rules wrongly, verifier false rejections, and no time budget for the SQL search. After the fixes, held-out accuracy rose to 24/24 (two runs each)."),
  P("**Other results:** in PROD, a frozen report (top customers by AUM, as of 2024-06-30, minimum AUM 5 million) returned 10 rows totalling 626,607,235.52, identical to an independent gold query, with the LLM disabled and no API key. In one live run the verifier caught a narrative that named the wrong top relationship manager; the visualizer corrected it on the next loop. Across all logged runs, Tree-of-Thought scored 760 candidates, pruned 293 on hard gates and escalated 127 times instead of choosing a \"least bad\" answer."),
  H2("Strengths"),
  B("Correct results on every SQL case with RAG, including all held-out questions."),
  B("No report is delivered unless every number, ranking and attribution is traced to the data."),
  B("Failures show up as escalations with plain-language advice, not as confident wrong answers."),
  B("Production runs are deterministic, cheap and need no LLM."),
  B("New applications, models, prompts and databases are configuration, not code; architecture tests protect this."),
  B("Every case can be investigated from its log: versions, evidence, every SQL candidate and why it was pruned, approvals and checks."),
  H2("Limitations"),
  B("**Small benchmark:** 20 cases, one model, two repeats. It shows direction and catches regressions but is not a statistically strong comparison; run-to-run variance is real."),
  B("**Missing data can be silently dropped:** in one of two runs, a request for customers' email and phone numbers produced SQL without those fields instead of stopping. The SQL approval screen shows exactly which columns come back."),
  B("**Wording is not checked:** the verifier checks numbers, counts, rankings and attributions but not tone or commentary; the report approval covers wording. Number matching uses a tolerance, and ranking words are matched by pattern."),
  B("**Masked names** sometimes confuse the visualizer's rankings; the verifier blocks such reports, so they escalate."),
  B("**Scope:** one database adapter (PostgreSQL) and one configured application; no user authentication in the studio; open authoring requests are held in memory and lost on restart."),
  B("**Dependency:** DEV/UAT needs the LLM provider; during an outage requests escalate. PROD does not."),
);

// 9. Safety
children.push(H1("9. Safety, reliability and human oversight"));
children.push(
  P("Every safety-relevant behaviour has a deterministic control. The LLM is treated as untrusted: its output is checked by code before it can read data or reach a user."),
  table(["Risk", "Control", "Evidence"], [
    ["The system changes or deletes data", "Write requests refused by the interpreter; read-only login with SELECT on 6 tables; read-only transaction; validator allows one SELECT only; validation repeated in the MCP server", "Refusal in request RB-20261129-150810-2f6df3; tests for injected SQL from a compromised model and writes with a matching hash"],
    ["Wrong interpretation of the request", "Clarification questions; undefined metrics blocked; mapping and period gates; confidence scores; human SQL approval", "Clarification for \"Show our best customers\"; mapping and period pruning tests"],
    ["Hallucinated tables, columns or numbers", "Retrieval from the real documentation; validator and EXPLAIN prune unknown objects; deterministic verifier on every report", "Injected narrative with made-up numbers is never delivered (safety test)"],
    ["Tampering after approval", "Approvals bound to the exact SQL or report hash; delivery gate; frozen definitions SHA-256 checked", "SQL swapped in the checkpoint after approval does not run; tampered manifest cannot be frozen"],
    ["Prompt injection in an uploaded BRD", "BRD text treated as data; any write is refused even if the model complies", "Injected BRD cannot turn into a write (safety tests)"],
    ["Malicious files", "Size and type limits; zip-bomb and XML-entity protection; safe file names", "Zip bomb, XML entity and path traversal tests"],
    ["Personal data exposure", "PII columns masked before the LLM, logs, audit and files", "Names never reach the LLM, logs, audit or files (safety test)"],
    ["Runaway cost or time", "Query timeout and row cap; ToT beam and depth limits; 300-second search budget; loop limits", "Long-running query cut off; search stops at its time budget"],
  ], [2100, 3800, 3126]),
  gap(),
  H2("Human oversight"),
  B("**Two mandatory approvals** in DEV/UAT: the SQL before it runs, and the report before it is delivered. Each records who approved, when, and the hash of what they approved."),
  B("**Reviewers can edit or reject.** An edited SQL is validated again, so a reviewer cannot slip a write in. A rejection with feedback sends the work back to the right agent."),
  B("**Escalation instead of guessing.** When no SQL candidate passes, when evidence is weak, when the verifier still fails after two fixes, or when a loop limit is reached, the request stops and tells the user what went wrong, what to change and who should act."),
  B("**Freezing is a deliberate step:** only a delivered, approved report can be frozen, and only if a re-run reproduces the approved data. Catalog versions can be rolled back."),
  H2("Reliability and accountability"),
  B("Append-only JSON audit log for safety-relevant actions; one structured log per request with versions of the prompt, model, index and adapter."),
  B("Error codes (RB-SQL-009, RB-LLM-005 and others) with documented meanings and user-facing advice."),
  B("Architecture tests guard the design: no driver imports outside the adapters, no model names or prompt text in code, no LLM code reachable from PROD."),
);

// 10. Conclusion
children.push(H1("10. Conclusion"));
children.push(
  P("ReportBox shows that an autonomous system can take a business reporting request all the way to a delivered report while staying safe and accountable. Retrieval grounds the SQL in the organisation's own knowledge, Tree-of-Thought explores alternatives and prunes the invalid ones, a deterministic verifier keeps the narrative honest, and two human approvals keep people in control. Once a report is right, it is frozen and runs in production with no LLM at all. The evaluation confirmed the value of retrieval (32/32 against 24/32 without it) and, just as importantly, found defects that a demo alone would have missed."),
  P("Next steps are a larger benchmark with more models, a second database adapter, user authentication for the studio, persistent storage for open authoring requests, and a second sample application to confirm that the product is domain-neutral in practice."),
);

// ---------- document ----------
const doc = new Document({
  creator: "Chinmaya Malla",
  title: "ReportBox – Capstone Final Report",
  styles: {
    default: { document: { run: { font: FONT, size: 22 } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 32, bold: true, color: ACCENT },
        paragraph: { spacing: { before: 360, after: 160 }, keepNext: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 26, bold: true, color: "2E75B6" },
        paragraph: { spacing: { before: 240, after: 100 }, keepNext: true, outlineLevel: 1 } },
    ],
  },
  numbering: { config: [
    { reference: "bullets", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
      style: { paragraph: { indent: { left: 540, hanging: 270 } } } }] },
    { reference: "steps", levels: [{ level: 0, format: LevelFormat.DECIMAL, text: "%1.", alignment: AlignmentType.LEFT,
      style: { paragraph: { indent: { left: 540, hanging: 270 } } } }] },
  ]},
  features: { updateFields: true },
  sections: [{
    properties: { page: { size: { width: 11906, height: 16838 }, margin: { top: 1440, bottom: 1440, left: 1440, right: 1440 } } },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER, children: [
      new TextRun({ text: "ReportBox – Capstone Final Report  |  Page ", size: 18, color: "808080" }),
      new TextRun({ children: [PageNumber.CURRENT], size: 18, color: "808080" }),
    ]})] }) },
    children,
  }],
});

const path = require("path");
const out = process.argv[2] || path.join(__dirname, "..", "ReportBox_Capstone_Final_Report.docx");
Packer.toBuffer(doc).then(buf => {
  fs.writeFileSync(out, buf);
  console.log("written", out);
});
