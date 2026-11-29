# Database Profile — Private Banking sample application

| | |
|---|---|
| Profiled | 2026-11-29 (Phase 0), read-only queries. Sample data added the same day, see §7 |
| Server | PostgreSQL 18.6 (Windows, x86_64), `localhost:5432` |
| Database | **`postgres`** (not `reportbox`; no `reportbox` database exists) |
| Schema with business data | `public` |
| Other schemas in the same database | `pgagent` (PostgreSQL job scheduler, 8 tables). **Must stay outside the ReportBox schema allowlist.** |

## 1. Tables and row counts

| Table | Original rows (ids) | After sample data (§7) | Primary key | Notes |
|---|---|---|---|---|
| `dim_customer` | 3 (1–3) | 63 | `customer_id` (SERIAL) | |
| `dim_account` | 3 (1–3) | 82 | `account_id` (SERIAL) | |
| `dim_product` | 3 (1–3) | 15 | `product_id` (SERIAL) | |
| `dim_date` | 3 (1–3) | 27 | `date_id` (SERIAL) | Surrogate key, **not** `YYYYMMDD` |
| `dim_relationship_manager` | 3 (1–3) | 15 | `rm_id` (SERIAL) | |
| `fact_portfolio` | 3 (4–6) | 2,451 | `portfolio_id` (SERIAL) | |

Sections 2–6 describe the **original** data as profiled in Phase 0.

All five foreign keys from `fact_portfolio` to the dimensions exist, and there are no orphan rows. There are no NULLs in any column.

## 2. Columns and actual values

| Table.column | Type | Distinct values in data |
|---|---|---|
| `dim_customer.name` | varchar(100) | Alice Tan, John Smith, Maria Lopez — **PII** |
| `dim_customer.segment` | varchar(50) | HNW, Retail, UHNW |
| `dim_customer.domicile` | varchar(50) | Singapore, Spain, USA |
| `dim_customer.risk_profile` | varchar(50) | Aggressive, Balanced, Conservative |
| `dim_account.account_type` | varchar(50) | Brokerage, Investment, Savings |
| `dim_account.currency` | varchar(10) | EUR, SGD, USD |
| `dim_account.opened_date` | date | 2019-03-01 … 2021-07-20 |
| `dim_account.status` | varchar(20) | Active, Closed |
| `dim_product.product_name` | varchar(100) | Balanced Growth Portfolio, Global Equity Fund, Government Bond 10Y |
| `dim_product.product_type` | varchar(50) | Bond, Equity, Fund |
| `dim_product.risk_level` | varchar(20) | High, Low, Medium |
| `dim_product.issuer` | varchar(100) | BlackRock, UBS, US Treasury |
| `dim_date.full_date` | date | 2023-01-15, 2023-03-10, 2023-07-25 |
| `dim_date.year / quarter / month / day` | integer | 2023 / 1, 3 / 1, 3, 7 / 10, 15, 25 |
| `dim_relationship_manager.name` | varchar(100) | David Brown, Emily Chen, Sarah Lee — **PII (employee)** |
| `dim_relationship_manager.region` | varchar(50) | Americas, APAC, EMEA |
| `dim_relationship_manager.department` | varchar(50) | Investment Advisory, Private Banking, Wealth Management |
| `dim_relationship_manager.hire_date` | date | 2015-09-15 … 2020-01-20 |
| `fact_portfolio.aum_value` | numeric | 300,000 … 12,000,000 |
| `fact_portfolio.revenue` | numeric | 1,500 … 60,000 |
| `fact_portfolio.nna_value` | numeric | −500,000 … 200,000 (negative values = net outflow) |

## 3. The fact data in full

| Date | Customer (segment) | Account | Product (type, risk) | RM (region) | AUM | Revenue | NNA |
|---|---|---|---|---|---|---|---|
| 2023-01-15 | Alice Tan (HNW) | Investment, USD, Active | Global Equity Fund (Equity, High) | Sarah Lee (APAC) | 5,000,000 | 25,000 | 200,000 |
| 2023-03-10 | John Smith (UHNW) | Savings, EUR, Active | Government Bond 10Y (Bond, Low) | David Brown (EMEA) | 12,000,000 | 60,000 | −500,000 |
| 2023-07-25 | Maria Lopez (Retail) | Brokerage, SGD, Closed | Balanced Growth Portfolio (Fund, Medium) | Emily Chen (Americas) | 300,000 | 1,500 | 10,000 |

Each customer, account, product and RM appears in exactly one fact row, on a different date.

## 4. Differences from the project documentation

| Item | Documentation says | Database has | Action |
|---|---|---|---|
| Database name | `.env.template`: `reportbox` | `postgres` | `.env` updated to `DB_NAME=postgres` |
| `dim_date.date_id` | Data dictionary sample `20240115` (YYYYMMDD) | Surrogate 1, 2, 3 | Knowledge base must say "surrogate key; filter on `full_date`/`year`/`month`, never on `date_id` patterns" |
| Date range | Dictionary samples 2024 | 2023 only | Scenarios use 2023 |
| `segment` | Retail, HNW, Corporate | HNW, Retail, UHNW | Use DB values in knowledge base |
| `risk_profile` | Conservative, Moderate, Aggressive | Conservative, Balanced, Aggressive | Use DB values |
| `account_type` | Savings, Current, Investment | Savings, Investment, Brokerage | Use DB values |
| `account.status` | Active, Dormant, Closed | Active, Closed | Use DB values |
| `product_type` | Mutual Fund, Bond, Equity | Fund, Bond, Equity | Use DB values |
| `region` | APAC, EMEA | APAC, EMEA, Americas | Use DB values |
| Volume | Architecture doc "next steps": 1000+ rows | 3 rows per table | **Open decision, see §6** |

In Phase 3, the knowledge base must be generated from the **live catalog plus the data dictionary's business meanings**, with sample values taken from the database. The dictionary's sample values are out of date.

## 5. Safety posture today

| Check | Current | Required (Phase 2) |
|---|---|---|
| Login roles | Only `postgres` (superuser) | Add `reportbox_reader`: CONNECT, USAGE on `public`, SELECT on the 6 tables only |
| `default_transaction_read_only` | off | `on` for `reportbox_reader` |
| `statement_timeout` | 0 (unlimited) | 30 s for `reportbox_reader` |
| App connects as | `postgres` | `reportbox_reader` |
| `pgagent` schema | Visible to `postgres` | Not granted to `reportbox_reader`; excluded from allowlist |

## 6. Impact of 3-row data volume (resolved: option 2, see §7)

The structure is correct and fully joinable, so SQL generation, validation, execution, MCP, approvals and PDF delivery can all be built and tested on this data. But with three rows:

- **Trends, top-N and grouping look trivial:** "monthly trend" has 3 points, "top 10" returns 3 rows, every group has 1 row.
- **Point-in-time AUM** (latest month only) returns a single customer, because each customer appears on only one date.
- **Verifier tests are weak**, because aggregation mismatches (double counting, wrong joins) rarely show up when every group has one row.
- **The RAG vs no-RAG evaluation** has few distinct correct answers to compare.

Options:
1. **Keep the 3 rows** and scale the scenarios down (works, but weaker demo and evaluation).
2. **Add more sample rows** to the existing `public` tables (e.g., ~50 customers, 24 monthly dates, ~2,000 fact rows) with a repeatable script that the owner runs once. The existing 3 rows are kept.
3. **Create a separate schema** (e.g., `pb_demo`) with larger synthetic data, and leave `public` untouched. Needs only a profile change in config.

## 7. Added sample data (2026-11-29)

The owner chose option 2. More rows were added to the same `public` tables by
`sql/private_banking/seed_sample_data.py`, which is deterministic (fixed random seed).

| Rule | Detail |
|---|---|
| Original rows | Untouched: ids 1–3, portfolio ids 4–6 |
| Added ids | Dimensions ≥ 1001, `portfolio_id` ≥ 100001; sequences moved past the new maximum |
| Remove / reload | `python sql/private_banking/seed_sample_data.py --remove`, then run it again without flags |
| Customers | 60 added: Retail 31 / HNW 22 / UHNW 10 in total; 10 domiciles (adds United Kingdom, Switzerland, UAE, India, Hong Kong, Canada, Brazil) |
| Relationship managers | 12 added, 4 per region (APAC, EMEA, Americas); customers are served by an RM from their domicile's region |
| Products | 12 added across Equity / Fund / Bond and Low / Medium / High risk |
| Accounts | 79 added (74 Active / 8 Closed in total); currencies add GBP, CHF, HKD |
| Dates | 24 month-end snapshots, 2023-01-31 … 2024-12-31 (`date_id` 1001–1024) |
| Facts | 2,448 added: one row per position (account × product) per month while the position is open; closed accounts stop early; some positions start later |
| Measures | `aum_value` = point-in-time balance at the snapshot; `revenue` and `nna_value` = flows for that month; 271 rows have negative NNA (outflows) |

Facts checked after loading: 0 orphan rows; 16 customers have AUM above 10 million at 2024-12-31; total revenue was about 5.74 M in 2023 and 6.79 M in 2024.

**Metric rule for the knowledge base (Phase 3):** AUM is a balance, never summed across dates. AUM "for a period" means the latest snapshot in that period. The 3 original rows are on mid-month dates (2023-01-15, 2023-03-10, 2023-07-25), so a query filtering on month-end dates will not include them. Use the latest snapshot per customer within the period when they must be included. Revenue and NNA may be summed over a period.
