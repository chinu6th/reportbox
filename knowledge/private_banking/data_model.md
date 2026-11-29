# Private Banking data model

## Star schema overview

The Private Banking application uses a star schema in PostgreSQL, schema `public`. One fact table, `public.fact_portfolio`, references five dimension tables: `public.dim_customer`, `public.dim_account`, `public.dim_product`, `public.dim_date` and `public.dim_relationship_manager`. All joins go from the fact table to a dimension on the matching `*_id` column.

## Fact table grain

`public.fact_portfolio` has one row per position per snapshot date. A position is a combination of customer, account and product. Each month-end snapshot records the position's assets under management (`aum_value`, a balance), the revenue earned during the month (`revenue`, a flow), and net new assets during the month (`nna_value`, a flow).

## Join paths

- Customer attributes: `fact_portfolio.customer_id = dim_customer.customer_id`
- Account attributes: `fact_portfolio.account_id = dim_account.account_id`
- Product attributes: `fact_portfolio.product_id = dim_product.product_id`
- Time: `fact_portfolio.date_id = dim_date.date_id`
- Relationship manager: `fact_portfolio.rm_id = dim_relationship_manager.rm_id`

Dimensions are not joined to each other directly. To relate a customer to a relationship manager, a product or an account, go through `fact_portfolio`. For example, "customers per region" joins `dim_customer` → `fact_portfolio` → `dim_relationship_manager`.

## Time dimension

`dim_date.date_id` is a surrogate key and carries no date meaning, so never filter on its value. Filter on `dim_date.full_date`, `year`, `quarter` or `month`. Monthly snapshots are the month-end dates from 2023-01-31 to 2024-12-31. Three historical rows sit on mid-month dates (2023-01-15, 2023-03-10, 2023-07-25). The latest snapshot date is `max(full_date)` among dates that have fact rows.

## Avoiding double counting

- Never sum `aum_value` across several snapshot dates. Pick one snapshot date, or take the latest snapshot per position in the period.
- When counting customers, use `COUNT(DISTINCT fact_portfolio.customer_id)`, because a customer has several positions and several months.
- A customer can hold more than one account and product, so customer-level AUM is the sum over that customer's positions at one snapshot date.
