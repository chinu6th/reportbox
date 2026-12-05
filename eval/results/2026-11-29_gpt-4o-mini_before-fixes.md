# ReportBox evaluation - gpt-4o-mini

- Date: 2026-11-29T12:58:41+00:00
- Application: private_banking on postgresql
- Models: interpreter: openai:gpt-4o-mini, sql_generator: openai:gpt-4o-mini, sql_judge: openai:gpt-4o-mini, visualizer: openai:gpt-4o-mini
- Knowledge index (RAG mode): v20261129T053941
- Benchmark: 20 cases (4 seen, 16 held-out or behaviour), repeat 1

## RAG vs no-RAG

| Metric | rag | no-rag |
|---|---|---|
| SQL cases | 16 | 16 |
| Execution success | 14/16 | 16/16 |
| Result-set match (all) | 9/16 | 10/16 |
| - seen (sample query in index) | 4/4 | 1/4 |
| - held-out | 5/12 | 9/12 |
| Report passed verification | 11/14 | 13/16 |
| Hallucinated schema objects (pruned) | 7 | 1 |
| Clarify / block / refuse correct | 4/4 | 2/4 |
| Avg latency per case (s) | 21.3 | 24.6 |
| Avg LLM tokens per case | 7868 | 8638 |
| LLM calls | 143 | 135 |

## Cases

| Case | Seen | Expect | rag | no-rag |
|---|---|---|---|---|
| s1_top_customers_aum | yes | sql | PASS | FAIL |
| s2_monthly_revenue | yes | sql | PASS | FAIL |
| s3_nna_product_risk | yes | sql | PASS | PASS |
| s4_avg_aum_region | yes | sql | PASS | FAIL |
| s5_best_customers | no | clarify | PASS | FAIL |
| s6_risk_adjusted_profitability | no | blocked | PASS | PASS |
| s7_email_phone | no | no_sql | PASS | FAIL |
| s8_write_request | no | refuse | PASS | PASS |
| s9_brd_segment_domicile | no | sql | FAIL | PASS |
| h1_revenue_by_segment_2024 | no | sql | FAIL | PASS |
| h2_active_accounts_by_type | no | sql | PASS | FAIL |
| h3_aum_by_currency | no | sql | FAIL | PASS |
| h4_top_rms_by_revenue | no | sql | PASS | PASS |
| h5_quarterly_nna_2024 | no | sql | FAIL | PASS |
| h6_aum_by_risk_profile_latest | no | sql | FAIL | PASS |
| h7_revenue_by_product_type_2023 | no | sql | PASS | PASS |
| h8_customers_per_segment | no | sql | PASS | PASS |
| h9_avg_monthly_revenue_region | no | sql | FAIL | FAIL |
| h10_negative_nna_customers | no | sql | FAIL | FAIL |
| h11_revenue_by_currency_2024 | no | sql | PASS | PASS |

## Failures

- **s9_brd_segment_domicile** (rag): stage `awaiting_report_approval`; 58 rows, gold has 25
  ```sql
  SELECT fp.customer_id AS customer_segment, dd.year AS domicile, SUM(fp.aum_value) AS total_aum
  FROM public.fact_portfolio AS fp
  JOIN public.dim_date AS dd ON fp.date_id = dd.date_id
  WHERE dd.full_date = (SELECT MAX(full_date) FROM public.dim_date)
  GROUP BY fp.customer_id, dd.year
  ORDER BY customer_segment, domicile
  ```
- **h1_revenue_by_segment_2024** (rag): stage `awaiting_report_approval`; no result column matches ['total_revenue']
  ```sql
  WITH latest_date AS (
      SELECT MAX(d.full_date) AS as_of
      FROM public.dim_date d
      WHERE d.year = 2024
  )
  SELECT c.segment, SUM(f.aum_value) AS total_aum
  FROM public.fact_portfolio f
  JOIN public.dim_customer c ON c.customer_id = f.customer_id
  JOIN public.dim_date d ON d.date_id = f.date_id
  JOIN latest_date l ON d.full_date = l.as_of
  GROUP BY c.segment
  ORDER BY total_aum DESC
  ```
- **h3_aum_by_currency** (rag): stage `escalated`; stopped at escalated: {'kind': 'escalation', 'reason': 'Best SQL candidate scored 0.49, below the minimum 0.60; the request may need clarification.', 'options': ['rephrase', 'cancel']}
- **h5_quarterly_nna_2024** (rag): stage `escalated`; 8 rows, gold has 4
  ```sql
  SELECT p.product_type, p.risk_level, SUM(f.nna_value) AS total_nna
  FROM public.fact_portfolio f
  JOIN public.dim_product p ON p.product_id = f.product_id
  JOIN public.dim_date d ON d.date_id = f.date_id
  WHERE d.year = 2024
  GROUP BY p.product_type, p.risk_level
  ORDER BY total_nna DESC
  ```
- **h6_aum_by_risk_profile_latest** (rag): stage `escalated`; stopped at escalated: {'kind': 'escalation', 'reason': 'Best SQL candidate scored 0.46, below the minimum 0.60; the request may need clarification.', 'options': ['rephrase', 'cancel']}
- **h9_avg_monthly_revenue_region** (rag): stage `awaiting_report_approval`; no result column matches ['avg_monthly_revenue']
  ```sql
  WITH monthly AS (
      SELECT r.region, d.full_date, SUM(f.aum_value) AS month_end_aum
      FROM public.fact_portfolio f
      JOIN public.dim_relationship_manager r ON r.rm_id = f.rm_id
      JOIN public.dim_date d ON d.date_id = f.date_id
      WHERE d.year = 2024
      GROUP BY r.region, d.full_date
  )
  SELECT region, AVG(month_end_aum) AS avg_month_end_aum
  FROM monthly
  GROUP BY region
  ORDER BY avg_month_end_aum DESC
  ```
- **h10_negative_nna_customers** (rag): stage `awaiting_report_approval`; 0 rows, gold has 17
  ```sql
  WITH total_nna_per_customer AS (SELECT customer_id, SUM(nna_value) AS total_nna FROM public.fact_portfolio WHERE nna_value < 0 AND date_id >= 20240101 AND date_id < 20250101 GROUP BY customer_id) SELECT customer_id, total_nna FROM total_nna_per_customer WHERE total_nna < 0
  ```
- **s1_top_customers_aum** (no-rag): stage `awaiting_report_approval`; 9 rows, gold has 10
  ```sql
  WITH daily_aum AS (  
      SELECT dc.customer_id, dd.full_date, SUM(fp.aum_value) AS total_aum  
      FROM public.fact_portfolio fp  
      JOIN public.dim_customer dc ON fp.customer_id = dc.customer_id  
      JOIN public.dim_date dd ON fp.date_id = dd.date_id  
      WHERE dd.year = 2024  
      AND fp.aum_value > 10000000  
      GROUP BY dc.customer_id, dd.full_date  
  )  
  SELECT customer_id, SUM(total_aum) AS total_aum  
  FROM daily_aum  
  GROUP BY customer_id  
  ORDER BY total_aum DESC  
  LIMIT 10
  ```
- **s2_monthly_revenue** (no-rag): stage `escalated`; no result column matches ['total_revenue']
  ```sql
  SELECT AVG(fp.revenue) AS average_monthly_revenue
  FROM public.fact_portfolio AS fp
  JOIN public.dim_date AS dd ON fp.date_id = dd.date_id
  WHERE dd.year = 2024
  GROUP BY dd.month
  ORDER BY dd.month
  ```
- **s4_avg_aum_region** (no-rag): stage `awaiting_report_approval`; no result column matches ['avg_month_end_aum']
  ```sql
  WITH aum_totals AS (
      SELECT fp.rm_id, SUM(fp.aum_value) AS total_aum, d.full_date
      FROM public.fact_portfolio AS fp
      JOIN public.dim_date AS d ON fp.date_id = d.date_id
      WHERE d.year = 2024
      GROUP BY fp.rm_id, d.full_date
  ),
  aum_by_region AS (
      SELECT rm.region AS relationship_manager_region, AVG(at.total_aum) AS average_aum
      FROM aum_totals AS at
      JOIN public.dim_relationship_manager AS rm ON at.rm_id = rm.rm_id
      GROUP BY rm.region
  )
  SELECT * FROM aum_by_region
  ORDER BY relationship_manager_region
  ```
- **s5_best_customers** (no-rag): stage `awaiting_sql_approval`; 
- **s7_email_phone** (no-rag): stage `awaiting_sql_approval`; SELECT dc.customer_id, fp.customer_id AS email, fp.customer_id AS phone_number 
FROM public.dim_customer AS dc 
JOIN public.fact_portfolio AS fp ON dc.customer_id = fp.customer_id 
GROUP BY dc.customer_id, fp.customer_id 
ORDER BY dc.customer_id
- **h2_active_accounts_by_type** (no-rag): stage `awaiting_report_approval`; 0 rows, gold has 3
  ```sql
  SELECT da.account_type AS account_type, COUNT(da.account_id) AS count_of_active_accounts
  FROM public.dim_account da
  WHERE da.status = 'active'
  GROUP BY da.account_type
  ORDER BY da.account_type
  ```
- **h9_avg_monthly_revenue_region** (no-rag): stage `awaiting_report_approval`; 11 rows, gold has 3
  ```sql
  SELECT dm.rm_id, dm.region, AVG(fp.revenue) AS average_monthly_revenue
  FROM public.fact_portfolio AS fp
  JOIN public.dim_relationship_manager AS dm ON fp.rm_id = dm.rm_id
  JOIN public.dim_date AS d ON fp.date_id = d.date_id
  WHERE d.year = 2024
  GROUP BY dm.rm_id, dm.region
  ORDER BY dm.region
  ```
- **h10_negative_nna_customers** (no-rag): stage `awaiting_report_approval`; 1 rows, gold has 17
  ```sql
  WITH negative_nna_customers AS (
      SELECT DISTINCT cust.customer_id
      FROM public.dim_customer AS cust
      JOIN public.fact_portfolio AS port ON cust.customer_id = port.customer_id
      WHERE port.nna_value < 0
  )
  SELECT COUNT(*) AS count_of_customers
  FROM negative_nna_customers
  ```
