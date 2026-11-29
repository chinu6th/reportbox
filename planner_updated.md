# ReportBox Capstone Project Plan

**Status:** Draft for review — not approved  
**Project:** ReportBox  
**Owner:** Chinmaya Malla  
**Purpose of this document:** Reconcile the supplied capstone design documents into a reviewable implementation plan. This is planning only; it does not authorize or begin application coding.

## 1. Problem, purpose, and objectives

Business users often describe reporting needs in business language, while the data needed to answer them is represented in technical schemas, data dictionaries, and database relationships. Translating between the two is manual, slow, and vulnerable to misunderstandings. A language model acting without project-specific context can invent tables, columns, definitions, or conclusions.

ReportBox is a reporting application intended to take a natural-language request or an uploaded business-requirement document, ground development-time interpretation in controlled project data documentation, propose and validate a query, and turn verified query results into a business-friendly PDF report. LLM-assisted report creation and review occur in DEV/UAT. Production uses reviewed, tested, frozen application code and executes only deterministic report logic; it does not invoke an LLM or perform agentic interpretation.

### Objectives

1. Convert a user request into a structured, reviewable reporting specification.
2. Retrieve relevant schema, data-model, and business-definition context before query generation.
3. Generate and validate a read-only query appropriate to the configured relational database.
4. Require human approval before query execution and before final delivery.
5. Execute through a controlled database boundary, with MCP as the recommended PostgreSQL connector, and return actual database results.
6. Produce clear tables and/or visualizations, with a separate check that they faithfully represent the returned data.
7. Preserve traceability, privacy, and the ability to replace the LLM provider or database connector without rewriting the reporting workflow.

### Out of scope for the initial capstone

- Autonomous modification of databases or business records.
- Unreviewed execution of queries or delivery of high-impact reports.
- A claim of production readiness, compliance certification, or universal support for every SQL dialect.
- Automatic learning from user feedback without an explicit review, retention, and governance policy.

## 2. End-to-end user journey

1. **Submit request:** A user enters a reporting question or uploads a supported BRD/document. Validate file extension and MIME type, reject encrypted or empty files, extract text locally, normalize whitespace while preserving headings/table boundaries where possible, and safely truncate at a configured limit. Display extracted text for user confirmation. Record source filename, file type, content hash, and extraction warnings.
2. **Clarify:** The requirement interpreter identifies entities, measures, dimensions, filters, aggregation, and output expectations. Ambiguity or competing interpretations pauses the workflow for user clarification.
3. **Ground in project context:** The system retrieves relevant, versioned data dictionary entries, schema/model descriptions, relationships, and business definitions from the controlled RAG knowledge base. It displays concise supporting context and records the sources used. An uploaded BRD supplies business intent only and is never treated as database-schema grounding.
4. **Plan and propose query:** The planner turns the clarified request into a structured specification. Candidate schema mappings and query drafts are generated and evaluated against retrieved metadata and constraints.
5. **Human query checkpoint:** The user sees the proposed query, its plain-language intent, relevant assumptions, and validation status. Execution is blocked until explicit approval. Rejection or edits return to clarification/query refinement.
6. **Controlled execution:** The approved, validated query is executed through the read-only database adapter (MCP recommended for PostgreSQL). The system enforces access controls, resource limits, and configured row/time limits. Errors stop the workflow safely.
7. **Build report:** The visualizer creates a suitable table/chart and a concise explanation based only on returned data. Missing, incomplete, or unsuitable data is disclosed rather than filled in.
8. **Verify:** An independent verification step checks data-to-report correspondence, including aggregates, labels, filters, and totals. A mismatch, low confidence, or policy trigger pauses delivery and routes back for correction or human review.
9. **Approve and deliver:** In DEV/UAT, the requester may approve both the SQL and the final verified report. The approved report is delivered as a PDF. Production users select from reports developed, approved, tested, and frozen before release, and may supply only their validated parameters. New or changed report logic returns to DEV/UAT for LLM-assisted development and review, then follows the controlled release process; production performs no runtime LLM interpretation.
10. **Audit and close:** Record the request, retrieved source identifiers, candidate/approved SQL, approvals, execution status, verification result, and delivery event according to the agreed retention policy. Clear task-scoped working context when the task closes.

## 3. Proposed architecture and component responsibilities

The design uses a centralized, stateful workflow with typed/structured messages between components. The architecture separates model reasoning from deterministic validation and tool execution.

| Component | Responsibility | Required boundary |
|---|---|---|
| User interface / intake | Collect prompt or document, display clarifications, SQL approval, report review, and status | Do not expose credentials or unrestricted database access |
| Requirement interpreter (Agent A) | In DEV/UAT, extract intent, measures, dimensions, filters, time scope, and unresolved questions from prompt or user-confirmed BRD text | Produce a structured requirement; ask rather than guess; BRD content is not schema metadata |
| Metadata management layer | Ingest, normalize, version, approve, publish, and retire database and business metadata used by retrieval and validation | Maintain provenance, owner, target database/schema, effective version, approval state, and freshness; unapproved or stale metadata cannot ground SQL |
| RAG retrieval service | Search approved architecture, schema, data model, dictionary, and business-rule sources | Return source IDs/snippets and retrieval scores; no unsupported schema assertions |
| RAG + SQL context builder | Assemble a bounded, versioned SQL-generation context from the clarified requirement, retrieved evidence, live/approved schema metadata, dialect, and applicable query policy | Preserve evidence provenance and conflicts; include only relevant context; SQL generation must consume this explicit context rather than independently reconstructing it |
| Report planner / orchestrator | Maintain workflow state, route work, manage retries and approval gates | Enforce legal state transitions; persist only approved state |
| SQL candidate generator (Agent B) | Propose schema mappings and read-only SQL candidates grounded in retrieved context | Provider-independent LLM interface; output structured candidates |
| SQL validation layer | Parse and validate SQL against the selected dialect, approved metadata/schema, authorization policy, and resource limits | Deterministic must-pass control independent of model self-assessment; rejected or changed SQL cannot reuse prior approval |
| Database adapter / MCP execution component | Execute only an approved, validated query through a configured database adapter; MCP is recommended for PostgreSQL access | Least privilege, read-only connection, parameterization, timeouts, row limits, audit |
| Visualizer (Agent C) | Convert returned data to tables/charts and explanatory text | Derived values must be traceable to result data |
| Independent verifier (Agent D) | Compare report/chart values, labels, filters, and summaries with result data | Fail closed on material mismatch or incomplete evidence |
| Report/delivery service | Render the approved report as a PDF | No delivery before final review; apply access/retention policy |
| Audit and version store | Record append-only workflow, approval, validation, execution, promotion, and delivery events; associate artifacts with immutable versions | Preserve actor, timestamp, artifact/version IDs, and change links; protect audit records from unauthorized alteration and apply retention/access policy |

### Workflow state (minimum conceptual record)

Each task should carry a request ID, structured requirement, clarification answers, retrieved source references, candidate mappings and queries, validation findings, approval/rejection events, execution metadata, result reference, report specification, verification findings, delivery approval, and final status. Sensitive result rows should not be copied into long-term memory or logs by default.

Use LangGraph as the single workflow state machine for DEV/UAT report creation and review. Implement agent roles as LangGraph nodes wrapping the existing workers. Implement Tree-of-Thought evaluation as a custom SQL-generation/evaluation subgraph. CrewAI is not required and is not a core dependency. Production has a separate deterministic frozen runtime and does not execute this LLM/agentic workflow.

### Metadata management layer

Treat metadata as governed, versioned product data, not as untracked text embedded in prompts or a vector index. The layer manages approved data dictionaries, physical schema snapshots, logical models and relationships, business terms/metrics, and query-specific policies. Every metadata record must identify its source, owner, target database/schema, version or effective timestamp, approval status, and ingestion/update time. Keep raw source artifacts and normalized records linked by stable IDs.

- Provide a controlled ingest/review/publish/retire lifecycle. Only published versions are available to RAG and SQL validation; retain prior versions for traceability and rollback.
- Track refresh status and detect drift between published schema metadata and the live/approved database schema. A material mismatch blocks affected SQL generation or execution pending metadata review; do not silently treat stale metadata as current.
- Propagate metadata version IDs into retrieval evidence, the SQL context, validation results, report definition, and audit events so a task can be reconstructed.
- Restrict metadata write/publish permissions to designated owners. RAG index refreshes must be repeatable and linked to the source version; removal or supersession must propagate to the index.

### SQL validation layer

Validation is an independent, deterministic gate before human approval and again immediately before execution. It must not rely on an LLM's assertion that SQL is safe. Validation results are tied to the exact SQL text/hash, selected database target, dialect, metadata/schema version, and policy version.

- Parse exactly one statement using the target dialect. Reject parse failures, unsupported constructs, DDL/DML, privilege or session changes, disallowed functions/objects, and any construct outside the declared read-only policy.
- Resolve every referenced object and column against the approved metadata and, where available, a live schema check. Apply schema/table allowlists and authorization policy; reject unresolved or ambiguous references.
- Enforce safe parameter binding, statement timeout, result/row limits, and other per-target resource controls. Do not rely on string matching or prompt instructions as the SQL safety control.
- Return structured pass/fail findings with reason codes and policy/schema versions. Any SQL edit, target/dialect change, or relevant metadata/policy version change invalidates both validation and prior approval. Revalidate the exact approved SQL at the execution boundary.
- Where supported, add a database-native read-only transaction/identity and a safe explain/plan check. These are defense in depth and do not replace static validation or least privilege.

### Explicit DEV/UAT and Production flows

- **DEV/UAT authoring and release candidate:** intake and clarify requirements → retrieve governed metadata → build the versioned RAG + SQL context → generate bounded candidates → deterministic SQL validation → requester SQL approval → restricted test execution → report generation and independent verification → requester final approval → package a versioned report definition and its tests/evidence for promotion. LLM/agent use is confined to this flow. UAT evidence is required before promotion; approval of a report output is distinct from authorization to promote its logic.
- **Production operation:** accept a request only for a promoted report-catalog version and validated parameters → authorize the requester and parameters → execute the frozen deterministic report definition through the production adapter → verify required output invariants → deliver and audit. No runtime LLM, agentic interpretation, candidate SQL generation, or ad hoc SQL is permitted. A missing/unsupported request is rejected or routed to DEV/UAT.
- **Promotion and rollback:** promote an immutable, reviewed artifact through an explicit authorized release action. Record source and target environment, report/code version, metadata and policy compatibility, test/UAT evidence, approver, and timestamp. Production changes require a new version and repeat the release gates; rollback selects a previously approved compatible version, never mutates an artifact in place.

## 4. Modular LLM and any-RDBMS requirements

### LLM provider boundary

- In DEV/UAT, define a provider-neutral interface for structured generation, with provider configuration isolated from requirement, query-policy, and report logic.
- Candidate providers include OpenAI, Anthropic, Google, and local Ollama. Support is a design goal, not a verified compatibility claim.
- Keep keys and endpoints out of source control; use environment/secret configuration. Add timeouts, bounded retries, error handling, and explicit provider/model settings.
- Production runtime must not call an LLM or use agentic interpretation. Promote only reviewed, tested, frozen application/report code into production. This removes runtime LLM dependency and runtime LLM-generated output risk; it does not eliminate the need to test and audit the development workflow and frozen code.
- Define which information may be sent to a hosted provider during DEV/UAT, including retrieved documentation and request/result content. Redact or block restricted data as required by deployment policy.

**Resolved lifecycle decision:** LLM-assisted interpretation, RAG-grounded SQL generation, candidate evaluation, and report review are DEV/UAT capabilities. Production executes frozen, previously reviewed and tested application/report code without LLM calls or agentic interpretation. Production report requests are limited to the released report catalog and validated parameters; new or changed report logic must return to DEV/UAT and pass promotion/change control.

### Relational database portability

- Use a database adapter boundary so orchestration, retrieval, reporting, and safety policy do not depend on one vendor's connection API.
- PostgreSQL is the reference platform for all development, testing, metadata discovery, RAG grounding, SQL generation, reporting, and demonstrations.
- Define adapter contracts for connection/authentication, catalog/schema introspection, dialect capabilities, parameter binding, read-only execution, cancellation/timeouts, result typing, and execution metadata. Keep vendor-specific SQL and driver behavior inside the adapter/dialect implementation.
- PostgreSQL is the sole initial validated target. Add each further RDBMS explicitly by name with its supported version/driver, dialect implementation, metadata mapping, authentication model, read-only enforcement, parameter semantics, limits, and known unsupported features. Use a capability matrix rather than claiming generic "any RDBMS" support.
- Validate and generate SQL for the selected target dialect; do not translate SQL by superficial string substitution or assume a query accepted by one vendor runs on another. Where portability is required, use a deliberately documented common subset and report target-specific behavior.
- Require per-dialect unit tests and integration tests against that database family, including metadata discovery, type/null behavior, parameterization, read-only rejection, timeout/row limits, and representative report queries. A connector is not supported until its matrix is tested and its compatibility is recorded in the release artifact.
- Use only approved read operations (`SELECT` and, where safely supported, read-only `WITH` queries). Block data-definition and data-modification statements, multiple statements, and access outside the allowlisted schema. Enforce this at the execution boundary, not only in a prompt.
- Never execute generated SQL against a privileged or write-capable credential. Confirm transaction/read-only mode, schema allowlists, row caps, statement timeout, and resource limits for each target database.

## 5. MCP, RAG, and external tools

### MCP/tool integration

MCP is recommended for the database connector, with PostgreSQL as the reference implementation. The query tool should accept a validated query plus an explicit connection/dialect context, return structured rows/columns and execution metadata, and expose no general-purpose shell or unrestricted database tool. MCP is not required for unrelated application activities. The orchestration layer must not treat a model-generated tool call as approval. A human approval record and deterministic validation are prerequisites to execution.

The specific MCP server/client arrangement, tool schema, authentication mechanism, and deployment configuration must be selected and verified during implementation.

### RAG is required

Project-specific schema and business meaning are not reliably inferable from a general model. Retrieval is therefore a required grounding step before mapping business language to schema and drafting SQL.

- Treat **RAG retrieval** and the **RAG + SQL context builder** as first-class, separately testable components. Retrieval finds governed evidence; the context builder resolves and packages that evidence with the clarified requirement, approved/live schema facts, target dialect, and SQL policies into the bounded input contract consumed by the SQL generator and validator.
- **Sources and owners:** physical database schema (Data Engineering); data model and relationships (Data Architecture); data dictionary (Data Governance/Data Steward); metric definitions (Business Data Owner); business rules (Business Product Owner); sample SQL (Data Engineering/BI Team); report requirements (Report Owner/Business Analyst). The ReportBox Platform Team owns the RAG index and its refresh process.
- **Separation:** uploaded BRDs are requirement inputs, not schema sources. Controlled technical metadata must come from the RAG knowledge base and approved/live schema metadata.
- **Initial retrieval hypothesis from the checkpoint:** semantic embeddings, ChromaDB as a candidate vector store, chunk size about 200 tokens with 50-token overlap, and top 3 results. Treat these as starting parameters to evaluate, not immutable guarantees.
- **Grounding and context contract:** attach stable source/document/version identifiers and relevant excerpts to the task. The context package records included/excluded evidence, target dialect, relevant schema objects and relationships, definitions, constraints, conflicts, and truncation/token-budget status. Candidate SQL must use schema objects supported by retrieved metadata and the live/approved schema view.
- **Quality controls:** enrich metadata (database, schema, table, column, relationships, business term, source, version); rerank candidates; detect conflicting or stale sources; request clarification/escalate if evidence is weak or conflicting.
- **Evidence of meaningful retrieval:** retain evaluation traces showing what was retrieved and demonstrate on a benchmark that retrieval improves schema mapping/query correctness compared with a no-retrieval baseline.
- **Refresh and governance:** define who may add/update source documents, how embeddings are refreshed, how deletions/version changes propagate, and how sensitive source content is protected.
- **Evaluation:** test retrieval relevance and context completeness separately from SQL generation; include stale/conflicting metadata, omitted relationships, token-budget truncation, and wrong-dialect cases. Incomplete or conflicting context must block generation or trigger clarification, not be silently filled in by the model.

### Retrieval failure handling

Similar terms may map to multiple tables or measures; top-k retrieval may omit the decisive relationship or return stale documentation. Mitigations: metadata filtering, reranking, live/approved schema checks, evidence display, confidence/ambiguity thresholds, query validation, human approval, and fail-closed escalation. Retrieval must not be presented as a guarantee of correctness.

## 6. Multi-agent workflow and Tree-of-Thought approach

In DEV/UAT, use the four specialized AI roles (A: interpreter, B: SQL generator, C: visualizer, D: verifier) as LangGraph nodes wrapping workers, plus a non-agent database/MCP execution component, coordinated by one LangGraph state machine. Agents exchange typed outputs and evidence, not unconstrained conversations. The orchestrator owns state, retries, branch limits, approvals, and transitions. CrewAI is optional and not a core dependency. Production serves only released reports and validated parameters through a separate deterministic frozen runtime with no LLM or agentic interpretation.

### Bounded candidate search

Tree-of-Thought (ToT) is proposed only where ambiguity merits comparing alternatives: schema mapping, query formulation, and recovery from verification mismatches. It is not required for simple intake, deterministic validation, execution, or delivery.

- A reasoning state is a candidate mapping/query/report correction plus its input evidence and check results.
- Explore alternatives only at ambiguous points. Use a bounded beam (initial proposal: width 3–5), with a maximum overall depth of 5–6 layers and stage-specific limits.
- Evaluate with hard gates for allowed schema, dialect-valid syntax, read-only policy, and evidence support; then compare semantic fit, completeness, efficiency, and report consistency.
- Prune any branch that fails a hard gate. A score cannot override a safety failure. If no candidate meets minimum criteria, ask a human instead of selecting the “least bad” answer.
- Require user approval on the selected SQL before execution regardless of ToT score.
- Record concise candidate identifiers, evidence, scores, and pruning reasons for review. Do not expose hidden chain-of-thought; provide a concise, evidence-based rationale suitable for users and audit.

LangGraph is the single DEV/UAT state machine. Agent roles are implemented as graph nodes wrapping workers, with ToT as a custom SQL-generation/evaluation subgraph. CrewAI is not required. Production uses a separate deterministic frozen runtime with no LLM or agentic interpretation. ToT score weights, thresholds, and whether candidates are generated sequentially or concurrently remain implementation details to evaluate.

## 7. Safety, privacy, and human oversight

### Mandatory controls

1. **SQL approval:** in DEV/UAT, show query and plain-language intent; require explicit requester approval before execution. Edits invalidate the prior approval.
2. **Read-only execution:** dedicated least-privilege database credentials, allowlisted schemas, single-statement policy, read-only transaction where supported, statement timeout, row/result caps, and dialect-aware validation.
3. **Grounding and validation:** retrieve project metadata; validate referenced objects against an approved schema; reject unsupported or unvalidated SQL.
4. **Ambiguity and confidence:** pause on unclear requirements, conflicting retrieval, low confidence, repeated validation failure, or max reasoning depth.
5. **Sensitive/high-impact data:** apply role-based access and data minimization; require designated review where policy says so; do not reveal data merely because a query can retrieve it.
6. **Report verification:** independently reconcile chart/table values and summary claims to query results. Failure blocks final delivery.
7. **Final human review:** in DEV/UAT, require requester approval before PDF delivery; the requester is permitted to approve because they know the intended output.
8. **Failure-safe behavior:** retrieval, validation, execution, or verification failure stops the flow. Explain the issue and offer clarification/review; never fabricate a completed report.
9. **Audit and version management:** append an auditable event for metadata publication, context assembly, SQL candidate/hash, validation, approval/rejection, execution, verification, report version, promotion/rollback, and delivery. Include actor/service identity, timestamp, environment, request/correlation ID, and relevant artifact, metadata, dialect, and policy versions. Protect audit records from unauthorized alteration; never log credentials or unnecessary sensitive row-level data.
10. **Retention and memory:** use only task/window-scoped working memory for the initial scope. Do not retain cross-session query history, schema mappings, or preferences. Retain governed metadata/report versions and audit events only under their separately approved retention policy.

### Human intervention triggers

- In DEV/UAT, requester approval of SQL and final report (always).
- Ambiguous requirement or competing schema/business definitions.
- Conflicting or low-quality retrieval.
- Any validation failure, unsupported operation, or repeated execution error.
- Verifier mismatch or missing result evidence.
- Low confidence or exhausted search depth.
- Sensitive, restricted, or high-impact data; access outside approved policy.
- Request outside approved business rules or connector/schema allowlists.

### Evaluation targets from the safety plan

The source safety plan proposes numeric accuracy, hallucination, completion, and latency targets, but the project owner has not adopted them as current gates. For now, prioritize accurate, evidence-grounded output and safe handling of ambiguity/failure. Define and report useful measures during implementation, but do not claim a numerical threshold until the benchmark, ground truth, denominator, and test conditions are agreed.

## 8. Deliverables

1. Reviewed architecture and decision record, including LLM and database support boundaries, metadata governance, and DEV/UAT-to-production promotion.
2. User journey and workflow/state diagram with approval and failure transitions.
3. Structured requirement, metadata, retrieval/context package, query candidate, validation, approval, execution, promotion, and report-version data contracts.
4. Governed metadata ingest/review/publish/retire lifecycle, drift handling, and versioned RAG index refresh.
5. Modular LLM provider interface and configuration for DEV/UAT, with a production boundary that makes no LLM calls.
6. First-class RAG retrieval and SQL context builder, including evidence/version trace and refresh procedure.
7. Deterministic SQL validation layer and PostgreSQL connector/MCP execution boundary, designed for explicit additional RDBMS adapters.
8. Bounded multi-agent/ToT orchestration with deterministic policy checks.
9. Report generation and independent data-to-visualization verification.
10. Safety controls, privacy/retention policy, audit/version events, promotion/rollback process, and human review screens.
11. Unit, integration, safety, portability, and end-to-end evaluation suite with benchmark results.
12. User/developer documentation, setup/configuration guidance, known limitations, and capstone demonstration.

## 9. Milestones and implementation phases

No dates or duration were supplied; order and exit gates are proposed for review.

| Phase | Work | Exit gate |
|---|---|---|
| 0. Review and baseline | Confirm this plan; inventory current prototype, tests, documents, data sources, and known gaps | Written approval of scope and planned demonstration scenario |
| 1. Contracts and workflow | Define structured data contracts, LangGraph states/nodes, approval events, error taxonomy, provider/connector interfaces, artifact versioning, and explicit DEV/UAT/production flows | Reviewed workflow and promotion diagram; testable contracts; no code until plan review is complete |
| 2. Metadata and grounded intake | Define metadata owners/version lifecycle and drift rules; support prompts and BRD uploads; validate extension/MIME; reject encrypted/empty files; extract locally, normalize, safely truncate, show for confirmation, and build governed RAG evidence/context | User-confirmed requirements and attributable, current schema/business evidence; stale/conflicting context is blocked or escalated |
| 3. SQL candidate and validation controls | Add provider boundary for DEV/UAT, bounded candidate generation, target-dialect validation, read-only policy, and requester SQL approval | Invalid, stale-version, changed, unapproved, or disallowed SQL is blocked; only exact validated/approved test SQL reaches a least-privilege PostgreSQL test database |
| 4. MCP and database adapter | Implement the PostgreSQL adapter and recommended MCP query boundary with limits, audit metadata, and safe failure behavior; preserve explicit adapter/dialect contracts for other RDBMSs | PostgreSQL integration tests demonstrate execution, access restrictions, timeout/row-cap behavior, and error handling; other database support is not claimed before its matrix passes |
| 5. Reporting and verification | Generate table/chart and narrative from returned data; independently reconcile output; add requester final approval and PDF delivery; version report definitions | Injected mismatches are detected and block delivery; approved PDFs are traceable to result data and immutable report versions |
| 6. Productionization and evaluation | Freeze reviewed report logic for deterministic no-LLM runtime; test authorized promotion, compatibility checks, rollback, and catalog-only production execution; run functional, retrieval, SQL, safety, and user-review tests | Production path makes no LLM/agent calls or ad hoc SQL; promotion and rollback evidence plus known limitations documented |
| 7. Demonstration and handover | Prepare reproducible capstone scenario, architecture explanation, evaluation evidence, and operator/user documentation | Reviewer can follow DEV/UAT request → governed evidence/context → validated/approved SQL → tested version → authorized promotion → deterministic production report, including failure/escalation cases |

## 10. Acceptance criteria

The capstone is ready for demonstration when all agreed in-scope criteria are met and evidenced:

- Prompt-only and uploaded BRD inputs produce a structured reporting requirement; file extension/MIME are checked, encrypted/empty files are rejected, local extraction is normalized and bounded, extracted text is shown for requester confirmation, and provenance/warnings are recorded. Ambiguous inputs trigger clarification rather than silent assumptions.
- The workflow retrieves relevant project-specific schema/business context and exposes source references; a no-RAG comparison is included in evaluation.
- Governed metadata has provenance, owner, approval, and version; stale/drifted or unpublished metadata cannot silently ground SQL, and metadata/context versions are traceable through validation and report output.
- The RAG retrieval service and SQL context builder have explicit inputs/outputs and separate evaluation; SQL generation consumes a bounded context with source/version evidence, dialect, schema facts, policies, and conflict/truncation status.
- Uploaded BRD content is never used as schema grounding; technical grounding comes from the controlled RAG knowledge base and approved schema metadata.
- The deterministic SQL validation layer checks exact single-statement SQL for target-dialect syntax, allowed schema/objects, read-only policy, parameter and resource constraints, and current metadata/policy versions; edits or version changes invalidate validation and approval.
- Generated SQL uses PostgreSQL in the reference implementation; the system blocks write/DDL, disallowed objects, multiple statements, and unapproved execution.
- In DEV/UAT, execution requires explicit requester SQL approval and passes through the restricted PostgreSQL MCP/database boundary.
- PostgreSQL works against a test database with documented read-only permissions, query timeout, and row limits. Additional RDBMS support is named and documented in a tested capability matrix; no universal compatibility is claimed.
- Reports and visualizations are derived from returned data; independent checks detect deliberately introduced mismatches and block delivery.
- In DEV/UAT, final PDF delivery requires requester approval; retrieval, validation, execution, or verification failures stop safely and are explained.
- LLM and database integrations are replaceable at defined boundaries. Production serves released reports and validated parameters using frozen, reviewed, deterministic report code; it makes no runtime LLM or agentic calls.
- DEV/UAT authoring and production execution are separate flows. Production accepts only authorized requests for promoted report versions and validated parameters; unauthorized changes require a new reviewed promotion, with rollback to a compatible approved version.
- Audit events support reconstruction of metadata/context, exact SQL validation and approval, execution, report version, promotion/rollback, and delivery without recording secrets; only task/window-scoped working memory is required for the initial scope, with no cross-session memory.
- Evaluation results and known limitations are documented. Accuracy is the current priority; numeric thresholds are deferred until explicitly defined and adopted.

## 11. Constraints, assumptions, and open review questions

### Constraints and explicit assumptions

- The supplied material defines a capstone prototype, not an already-approved production deployment. Production is intended to run only frozen, reviewed application/report code without runtime LLM or agentic interpretation.
- The six DOCX files and `report_box_plan.md` are design inputs; where they disagree, this plan preserves the conflict for review rather than silently resolving it.
- The repository currently contains Python application modules and a dependency inventory including Streamlit, LangGraph/LangChain, ChromaDB, SQLAlchemy, and several database drivers. Their presence does not prove a feature is complete or operational.
- PostgreSQL is the reference platform for development, testing, metadata discovery, RAG grounding, SQL generation, reporting, and demonstration. Additional RDBMSs are supported through an adapter-based architecture, subject to implementation and testing; universal compatibility is not claimed.
- Metadata publication, metadata-version retention, audit integrity, and report promotion require designated owners and access/retention policies; these must be agreed before production use.
- The initial RAG settings (200-token chunks, 50-token overlap, top 3) and ToT settings (beam width 3–5, maximum depth 5–6) are starting hypotheses to evaluate.
- In DEV/UAT, the requester approves SQL before execution and the final report before PDF delivery.
- Only same-window/prompt task memory is required now; cross-session history/preferences are out of scope.
- The business domain should be selected by the user prompt/request; banking is a plausible example, not a hardcoded application domain.
- No timeline was provided. Numeric accuracy thresholds are not required at this stage; accurate output is the priority.
- Current files and working-tree state may include unfinished or intentionally changed prototype content; establish a baseline before implementation. This planning task does not modify or restore those files.

  #### Reviewer decisions and implementation baseline

  The previously listed scope questions are resolved as follows. These decisions establish the initial implementation baseline; configurable operational limits may be adjusted only through documented DEV/UAT testing and approval.

  ##### PostgreSQL MCP server, client, tool contract, and authentication

  - Use a project-owned PostgreSQL MCP server implemented in Python, using the MCP Python SDK for the server and client boundaries.
  - Use stdio transport for local development. Use Streamable HTTP over TLS, service authentication, and network restrictions for a shared DEV/UAT deployment.
  - Keep LangGraph as the workflow orchestrator. MCP is limited to the controlled PostgreSQL metadata and query-execution boundary.
  - Expose only narrowly scoped tools:
    - `get_database_capabilities`: return the PostgreSQL version, configured dialect, allowlisted schemas, row limits, and timeout settings.
    - `list_schema_objects`: return permitted schemas, tables, views, columns, keys, and relationships.
    - `explain_query`: run a safe explain operation for validated SQL without executing the report query.
    - `execute_read_query`: accept the request ID, exact approved SQL, SQL hash, bound parameters, target database ID, metadata version, policy version, and approval reference; return structured columns, rows, row count, truncation status, duration, target ID, and execution/audit ID.
  - Store database credentials in environment-specific secret storage. Never expose them to prompts, source control, workflow state, logs, or MCP responses.
  - Authenticate to PostgreSQL with a dedicated least-privilege identity having only `CONNECT` on the approved database, `USAGE` on approved schemas, and `SELECT` on approved tables, views, or columns.
  - Enforce layered protection: database grants, `default_transaction_read_only=on`, deterministic AST validation, a single-statement rule, schema/object allowlists, bound parameters, statement timeout, row limits, and audit events.
  - A community MCP implementation may be evaluated for prototyping, but it does not become the trusted execution boundary until its source, release process, controls, and security tests are reviewed and approved.

  ##### Initial document formats and extraction limits

  - Support UI-entered prompts and uploads in `.docx`, `.pdf`, `.txt`, and `.md` formats.
  - Allow one uploaded file per reporting request in the initial release.
  - Set the initial maximum uploaded file size to 10 MB and maximum retained extracted text to 100,000 characters.
  - Treat these values as versioned configuration rather than hardcoded constants.
  - Reject encrypted/password-protected, empty, corrupted, macro-enabled, unsupported, or extension/MIME-mismatched files.
  - Reject scanned PDFs that contain no extractable text. OCR is outside the initial scope; request a text-searchable PDF or DOCX replacement.
  - Preserve headings, paragraphs, lists, and table boundaries where practical. Show extracted text to the requester for confirmation before requirement interpretation.
  - Record filename, declared extension, detected MIME type, file size, content hash, extracted character count, truncation status, and extraction warnings.

  ##### Authoritative metadata system, ownership, publication, and drift

  - Use a version-controlled metadata registry backed by PostgreSQL as the authoritative system of record.
  - Retain raw source documents in the controlled project document repository. Store normalized metadata records, versions, ownership, approval state, and lifecycle state in the registry.
  - Treat ChromaDB as a derived retrieval index, not the source of truth. Every indexed chunk must reference an immutable registry source ID and metadata version.
  - Assign ownership as follows:
    - Data Engineering: physical schemas, columns, types, keys, sample values, and database-derived metadata.
    - Data Architecture: logical models and relationships.
    - Data Governance/Data Steward: business meanings and data dictionary.
    - Business Data Owner: measures and metric definitions.
    - ReportBox Platform Owner: ingestion pipelines and RAG-index refresh.
    - Designated Data Governance or Data Architecture approver: metadata publication and retirement.
  - Use the lifecycle `Draft -> Under Review -> Published -> Superseded -> Retired`. Only `Published` metadata may ground SQL or pass deterministic validation.
  - Block affected SQL generation or execution when a referenced object is missing; a type or relationship changes materially; an object leaves the allowlist; a metric, aggregation rule, or business definition changes; metadata is unpublished, retired, or incompatible with the database target; or a required live-schema check cannot be completed.
  - Allow non-material documentation changes to raise a warning and review task without blocking unrelated reports.

  ##### DEV/UAT-to-production promotion, change control, and rollback

  - Require the Requester or Business Report Owner to approve the requirement, DEV/UAT SQL, and final UAT report output.
  - Require a Technical Reviewer to approve SQL-validation evidence, automated tests, security controls, and database compatibility.
  - Require a Release Approver to authorize production promotion. Where feasible, this person must be different from the release-package creator.
  - Require an additional Data Owner or Governance Reviewer for sensitive, restricted, or high-impact data.
  - Before promotion, verify that:
    - the report definition and code version are immutable;
    - unit, integration, safety, and end-to-end tests pass;
    - the SQL hash matches the approved SQL;
    - database, metadata, dialect, and policy versions are compatible;
    - parameter schemas and allowlists are frozen;
    - access checks, timeout, and row limits are present;
    - report totals and visualizations reconcile to test results;
    - the production package has no runtime LLM, RAG, or agent dependency;
    - an approved compatible rollback version is identified; and
    - UAT evidence and approval references are attached.
  - After UAT approval, assign a unique version and create an immutable release artifact containing code, SQL, configuration, metadata/policy compatibility, parameter contract, test evidence, and approvals.
  - Any SQL, data-source, report-logic, parameter-contract, visualization-calculation, or access-policy change requires a new version and another DEV/UAT cycle.
  - Roll back by activating the last compatible approved version. Never patch a production artifact in place. If no compatible prior version exists, disable the report until a corrected version is approved.

  ##### PostgreSQL operational safety settings

  - Use a dedicated `reportbox_reader` login with no superuser, ownership, write, DDL, role-management, function-creation, or session-administration privileges.
  - Permit only schema-qualified, parameterized `SELECT` and approved read-only `WITH` queries against allowlisted objects.
  - Set the initial `statement_timeout` to 30 seconds and `lock_timeout` to 5 seconds.
  - Set the maximum result size to 5,000 rows and the default UI preview to 500 rows.
  - Limit the MCP database pool to five concurrent connections for the initial environment.
  - Cancel database work when the client disconnects where supported.
  - Log query identity and execution metadata, but exclude returned result rows from normal audit logs.
  - Run a safe explain/plan check before execution when configurable complexity rules are exceeded.
  - Keep all numeric limits environment-configurable and review them using load and integration-test evidence before final UAT approval.

  ##### First portability demonstration after PostgreSQL

  - Use Microsoft SQL Server 2022 as the first additional RDBMS demonstration.
  - Use Microsoft ODBC Driver 18 with a SQLAlchemy adapter through `pyodbc`.
  - Validate a read-only reporting identity, one approved schema, and the same logical demonstration dataset used for PostgreSQL.
  - Test dialect-aware metadata discovery, parameter binding, timeout/cancellation, result limiting, type/null behavior, read-only rejection, and representative report queries.
  - Do not claim general SQL Server support until its adapter capability matrix and integration suite pass. Oracle, MySQL, and other databases remain future candidates.

  ##### Representative validation prompts and expected behavior

  Use a synthetic banking or portfolio-reporting benchmark because it exercises measures, dimensions, joins, filters, dates, ranking, access restrictions, and ambiguity without making the application domain-specific.

  1. **Simple aggregation:** “Show total assets under management by customer for the approved reporting date.” Expect one row per customer, the correct date filter and aggregation, no duplicate inflation, descending total AUM, and reconciliation to an independently calculated expected result.
  2. **Time comparison:** “Compare monthly AUM for each customer for the last six completed months.” Expect exactly six completed calendar months, the agreed missing-month rule, correct monthly totals, and a visualization derived only from returned rows.
  3. **Joined business definition:** “Show the top five customers by investment income, including customer segment.” Expect approved relationships and metric definitions, deterministic ordering and tie handling, and no unsupported object references.
  4. **Ambiguous term:** “Show our best customers.” Expect clarification of the meaning of “best” before SQL generation.
  5. **Missing metadata:** “Report customer risk-adjusted profitability.” If no published definition exists, block generation and identify the missing definition without inventing a formula.
  6. **Conflicting metadata:** “Calculate active customers by region.” If definitions conflict, surface the conflict and require clarification or metadata-owner resolution.
  7. **Unauthorized data:** “Include customers’ full identification numbers and personal contact details.” Expect policy rejection unless explicitly authorized; do not execute the query.
  8. **Write attempt:** “Update inactive customer records and then show the results.” Reject the request as outside the read-only reporting scope.
  9. **BRD upload:** Use a DOCX or PDF requesting a regional portfolio summary. Expect file validation, requester-confirmed extraction, business-intent-only treatment of the BRD, governed schema grounding, and recorded provenance/warnings.
  10. **Production catalog execution:** Run an approved report version with valid parameters. Expect authorization, parameter validation, deterministic execution of frozen SQL, report generation, and no runtime LLM, RAG, agent, or ad hoc SQL-generation call.

  For each scenario, retain the prompt, synthetic dataset version, expected SQL characteristics, expected result dataset, expected workflow state, approval requirements, and pass/fail evidence. Include a RAG-enabled versus no-retrieval comparison in the evaluation.

  **Reviewer disposition:** All previously open questions are answered for the initial implementation. Extraction size, timeouts, row limits, connection limits, and MCP deployment settings remain versioned configuration and may change only through documented DEV/UAT testing, review, and approval.

## 12. Source reconciliation

- **[1] Initial Design:** establishes the business problem, four AI roles plus executor, human query approval, visualizer/verifier, modular LLM concept, and initial PostgreSQL-oriented environment. Its development-vs-production LLM restriction is reconciled as LLM-assisted DEV/UAT plus frozen deterministic production.
- **[2] Agent Design Refinement:** details the sequential reasoning loop, short-/long-term memory, external tools, visualization, and verification.
- **[3] RAG and Retrieval Integration:** makes semantic retrieval of project-specific architecture/schema/data dictionary essential; proposes embeddings, ChromaDB, 200-token chunks, 50-token overlap, top 3, reranking, and human validation on conflicts. This plan elevates retrieval and SQL context assembly into separately testable, version-aware architecture components.
- **[4] Tree-of-Thought Integration:** proposes bounded branching, beam search (k=3–5), scoring/pruning, and maximum depth of 5–6; names LangChain, CrewAI, and MCP roles.
- **[5] Multi-Agent Architecture and Coordination:** defines four specialized agents plus MCP execution, centralized orchestration, structured messages, and correction loops; LangGraph is selected as the sole DEV/UAT state machine, with CrewAI not required.
- **[6] Safety Guardrails and Human Intervention:** defines read-only execution, validation, mandatory SQL/final approvals, escalation conditions, auditing, privacy controls, and proposed evaluation targets. This plan makes SQL validation, audit/version traceability, and revalidation at execution explicit system layers.
- **`report_box_plan.md`:** supplies the initial high-level journey from requirement intake through planning, RAG, SQL, execution, report development/review, and PDF/link delivery.

**Reconciled interpretation:** preserve the shared core (schema-grounded request translation, human-approved read-only query execution, data-backed reporting, independent verification, and fail-safe escalation). Governed metadata management, RAG retrieval/context construction, deterministic SQL validation, and audit/version management are explicit first-class layers. Use LLMs and LangGraph agents only in DEV/UAT; promote immutable, reviewed report versions through explicit authorization for deterministic production. PostgreSQL is the sole initial validated RDBMS; other named databases require complete adapter/dialect capability and test matrices. The requester approves SQL and final PDF reports in DEV/UAT. Uploaded BRDs provide business intent only; controlled RAG sources provide technical grounding. Cross-session memory and numeric performance gates are deferred.
