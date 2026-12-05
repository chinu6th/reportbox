
SELECT
    customer_id,
    SUM(aum_value) AS total_aum
FROM fact_portfolio
GROUP BY customer_id
ORDER BY total_aum DESC
LIMIT 10
