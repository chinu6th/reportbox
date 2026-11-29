-- Approved sample queries for the Private Banking application (PostgreSQL).
-- One RAG chunk per query. Each query starts with "-- name:" and "-- question:" lines.
-- All queries are verified against the live data by tests/integration/test_knowledge_base.py.

-- name: top_customers_by_aum_latest
-- question: Top 10 customers by AUM at the latest month-end, AUM above 10 million
WITH latest AS (
    SELECT MAX(d.full_date) AS as_of
    FROM public.fact_portfolio f JOIN public.dim_date d ON d.date_id = f.date_id
)
SELECT c.customer_id, c.segment, SUM(f.aum_value) AS total_aum
FROM public.fact_portfolio f
JOIN public.dim_customer c ON c.customer_id = f.customer_id
JOIN public.dim_date d ON d.date_id = f.date_id
JOIN latest l ON d.full_date = l.as_of
GROUP BY c.customer_id, c.segment
HAVING SUM(f.aum_value) > 10000000
ORDER BY total_aum DESC
LIMIT 10;

-- name: monthly_revenue_trend
-- question: Monthly revenue trend for 2024
SELECT d.year, d.month, SUM(f.revenue) AS total_revenue
FROM public.fact_portfolio f
JOIN public.dim_date d ON d.date_id = f.date_id
WHERE d.year = 2024
GROUP BY d.year, d.month
ORDER BY d.year, d.month;

-- name: nna_by_product_type_and_risk
-- question: Net new assets by product type and risk level in 2024
SELECT p.product_type, p.risk_level, SUM(f.nna_value) AS total_nna
FROM public.fact_portfolio f
JOIN public.dim_product p ON p.product_id = f.product_id
JOIN public.dim_date d ON d.date_id = f.date_id
WHERE d.year = 2024
GROUP BY p.product_type, p.risk_level
ORDER BY total_nna DESC;

-- name: aum_by_segment_at_date
-- question: AUM by customer segment as of 2024-12-31
SELECT c.segment, SUM(f.aum_value) AS total_aum, COUNT(DISTINCT f.customer_id) AS customers
FROM public.fact_portfolio f
JOIN public.dim_customer c ON c.customer_id = f.customer_id
JOIN public.dim_date d ON d.date_id = f.date_id
WHERE d.full_date = DATE '2024-12-31'
GROUP BY c.segment
ORDER BY total_aum DESC;

-- name: average_month_end_aum_by_region
-- question: Average month-end AUM managed per relationship manager region in 2024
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
ORDER BY avg_month_end_aum DESC;

-- name: revenue_by_region_and_year
-- question: Revenue by relationship manager region per year
SELECT r.region, d.year, SUM(f.revenue) AS total_revenue
FROM public.fact_portfolio f
JOIN public.dim_relationship_manager r ON r.rm_id = f.rm_id
JOIN public.dim_date d ON d.date_id = f.date_id
GROUP BY r.region, d.year
ORDER BY r.region, d.year;

-- name: customers_by_domicile_latest
-- question: Number of customers and AUM by country of residence at the latest month-end
WITH latest AS (
    SELECT MAX(d.full_date) AS as_of
    FROM public.fact_portfolio f JOIN public.dim_date d ON d.date_id = f.date_id
)
SELECT c.domicile, COUNT(DISTINCT f.customer_id) AS customers, SUM(f.aum_value) AS total_aum
FROM public.fact_portfolio f
JOIN public.dim_customer c ON c.customer_id = f.customer_id
JOIN public.dim_date d ON d.date_id = f.date_id
JOIN latest l ON d.full_date = l.as_of
GROUP BY c.domicile
ORDER BY total_aum DESC;

-- name: revenue_margin_2024
-- question: Revenue margin (revenue divided by average AUM) by product type in 2024
WITH monthly AS (
    SELECT p.product_type, d.full_date, SUM(f.aum_value) AS aum, SUM(f.revenue) AS revenue
    FROM public.fact_portfolio f
    JOIN public.dim_product p ON p.product_id = f.product_id
    JOIN public.dim_date d ON d.date_id = f.date_id
    WHERE d.year = 2024
    GROUP BY p.product_type, d.full_date
)
SELECT product_type, SUM(revenue) AS revenue_2024, AVG(aum) AS avg_aum,
       ROUND(100 * SUM(revenue) / NULLIF(AVG(aum), 0), 3) AS revenue_margin_pct
FROM monthly
GROUP BY product_type
ORDER BY revenue_margin_pct DESC;
