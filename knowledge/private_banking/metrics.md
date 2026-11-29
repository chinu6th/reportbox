# Private Banking metric definitions

## AUM (assets under management)

Definition: market value of client positions at a snapshot date. Column: `public.fact_portfolio.aum_value`.
AUM is a balance (point in time). Never add AUM across dates.
- AUM as of a date: `SUM(aum_value)` for rows with `dim_date.full_date = <that date>`.
- AUM for a period (month, quarter, year): AUM at the latest snapshot date inside the period.
- Average AUM over a period: the average of the month-end AUM totals in the period.
- AUM per customer, segment, region or product: group the rows of a single snapshot date.
When the request gives no date, use the latest snapshot date, `max(full_date)` among dates with fact rows, and say so in the report.

## Revenue

Definition: fees and commissions earned on client positions during the month. Column: `public.fact_portfolio.revenue`.
Revenue is a flow. Sum it over the months of the requested period. Monthly revenue is grouped by `dim_date.year, dim_date.month`.

## NNA (net new assets)

Definition: client money flowing in minus money flowing out during the month. Column: `public.fact_portfolio.nna_value`.
NNA is a flow. Sum it over the months of the requested period. Negative NNA means a net outflow and must be shown as negative, not removed.

## Customer count

Definition: number of distinct customers holding at least one position at a snapshot date, or in a period.
Use `COUNT(DISTINCT fact_portfolio.customer_id)`; never count fact rows.

## Revenue margin

Definition: revenue in a period divided by average AUM in the same period. On a yearly basis, use annual revenue / average month-end AUM. Express it as a percentage.

## Metrics that are NOT defined

There is no approved definition for risk-adjusted profitability, customer lifetime value, churn or "active customer". If a request needs one of these, it must be clarified with the business owner. A formula must not be invented.
