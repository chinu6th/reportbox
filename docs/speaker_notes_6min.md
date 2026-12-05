# ReportBox: 6-minute speaker notes

For the deck `docs/ReportBox_2min_presentation_v5.pptx` (12 slides). The notes run about 6 minutes at a steady pace, about 150 words a minute. Times in brackets are targets; the running total is on the right.

---

## Slide 1: Title  (0:15 · 0:15)

Good morning. I'm Chinmaya, and this is ReportBox.

ReportBox turns a business question, asked in plain language, into a verified report that people approve. Once a report is approved, it runs every period without AI.

The one idea to remember: **the AI drafts, people decide, and production runs without AI.**

## Slide 2: The problem  (0:30 · 0:45)

Every organisation has the same gap. People ask in business language, but the data sits in tables and columns with different names. So each request goes to an analyst and a developer, who write the SQL and the report by hand. Then someone checks the numbers by hand. It can take weeks, and a wrong total can still get through.

ReportBox serves:
- **business users**, who ask in plain language or upload a requirement document;
- **developers**, who review instead of writing from scratch;
- **data owners**, who own the terms, the rules and the report catalog.

## Slide 3: How it works  (0:40 · 1:25)

- **Agent A** interprets the request, and asks a question instead of guessing.
- **Retrieval** grounds the request in the application's own documents.
- **Agent B** searches for the right SQL with Tree-of-Thought: it writes several candidates, rejects any that break a rule, and scores the rest.
- **A developer approves the SQL**, and the SQL runs read-only.
- **Agent C** builds the charts and narrative.
- **Agent D**, with no AI, recomputes every number.
- **A second person approves the report.**

Approved reports are frozen and run in production with no AI.

## Slide 4: Set up for any business  (0:30 · 1:55)

ReportBox has no business domain built in; it ships blank.

On the **Setup page** you name your business, connect a read-only database, add your business terms, and set your data policy. From then on, every prompt example, message and suggestion uses **your** words. The build fails if a domain term appears in the code.

## Slide 5: RAG  (0:40 · 2:35)

The best part of retrieval is that **every project document grounds the answer**. The team places its documents in the application's knowledge folder:
- the data dictionary;
- the business glossary;
- mapping documents and data lineage, as Excel or CSV, where each row becomes its own searchable chunk;
- architecture documents, in Word, PDF or Markdown;
- metric rules and the data model;
- approved sample queries;
- links to other project documents.

The index is built **offline**: split, embedded, smoke-tested and versioned, so a bad build never goes live. For each request, it retrieves ten candidates, reranks them by meaning, keywords and metadata, and keeps the best three. The tables, columns, mappings and rules in that evidence go into the SQL prompt, and each piece of evidence is recorded in the case log.

The result: **32 out of 32 correct result sets with RAG, against 24 without.**

## Slide 6: 26 chart types  (0:25 · 3:00)

Reports can use 26 chart types: comparison, trend, composition, distribution, and flows and maps. The model picks views the data supports, and code fixes common mistakes. Then the verifier recomputes every plotted value before anyone sees it.

## Slide 7: When a request stops  (0:30 · 3:30)

When a request can't be answered safely, users no longer see "No SQL candidate passed validation". ReportBox explains:
- **what happened**;
- **what to change**;
- **who should act**.

It shows how it read the request, and it offers **a reworded request** you can send with one click. None of this needs AI.

## Slide 8: Results  (0:25 · 3:55)

On a 20-case benchmark of a sample application, with retrieval, every SQL run returned the correct result, including questions it had no similar example for.

A request becomes a verified draft in about **47 seconds**, and more than **450 automated tests** protect the system. The benchmark is still small, and growing it is next.

## Slide 9: Safety and oversight  (0:25 · 4:20)

Trust comes in three layers:
- **Safety**: no writes, SQL checked twice, a read-only login, and personal data masked.
- **Reliability**: code that doesn't use AI checks every number, and the system stops and explains instead of guessing.
- **Oversight**: two human approvals, each tied to exactly what was approved.

## Slide 10: Observability  (0:40 · 5:00)

You can see every request end to end. One **request id** links everything.

- **The event log** writes every step as one JSON line: time, step, agent, outcome, duration, error code, model, prompt version, tokens and index version. There is one file per request.
- **The Case log page** opens any request as a timeline: its evidence, SQL candidates and scores, approvals, checks and errors. It can be exported as a report.
- **The audit trail** records approvals, freezes and production runs, each with its hash.

This chart comes straight from one request's log. Most of the time is spent on the SQL search, and the verifier takes a fraction of a second. Every error has a code and an action, and secrets never reach the logs.

## Slide 11: Going live  (0:45 · 5:45)

Going live takes six steps:
1. approve the report in development or test;
2. freeze it, so if anyone edits it, production refuses to run it;
3. install the production server with no AI packages;
4. configure it with AI switched off;
5. verify it;
6. run the catalog app with scheduled runs.

What you get: no AI cost per run, the same approved SQL every period, and roll-back in one command. Still to add: sign-in, scheduled e-mail and more database types.

## Slide 12: Close  (0:15 · 6:00)

ReportBox works for any business: your documents, your terms, two human approvals, every number checked, and no AI in production.

Everything is in the public GitHub repository. Let me show it to you live.

---

### If you are short of time
- Shorten slide 3 to the two human checkpoints and "no AI in production" (saves about 20 s).
- Skip slide 6, the charts, and mention them during the demo (saves about 25 s).

### Likely questions
- **"Which documents can I add to the knowledge base?"** Markdown, text, Word, PDF, Excel, CSV, YAML and SQL, in subfolders too. Folder or file names such as `mapping` or `lineage` set the document type. Scanned PDFs without text are skipped with a warning.
- **"Are document links fetched?"** No. The title and description are indexed so answers can cite the link, but the index is built offline from controlled files only.
- **"How do I find out why a request failed?"** Open the request id on the Case log page, or run `python -m src.tools.case_report <request_id>`.
- **"What does SHA-256-checked / fingerprinted mean?"** Production runs only the exact report that was approved. If anyone changes the file, the fingerprint no longer matches and the report refuses to run.
- **"Can it change our data?"** No. The database login is read-only, and every query is checked twice before it runs.
