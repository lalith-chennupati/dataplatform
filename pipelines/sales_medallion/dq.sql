WITH counts AS (
    SELECT
        (SELECT count(*) FROM ${env}_sales_curated.orders) AS curated_cnt,
        (SELECT count(DISTINCT order_id) FROM ${env}_sales_curated.orders) AS distinct_orders,
        (SELECT count(*) FROM ${env}_sales_curated.orders WHERE amount <= 0) AS non_pos_cnt,
        (SELECT count(*) FROM ${env}_sales_curated.orders_quarantine) AS quar_cnt,
        (SELECT coalesce(sum(amount), 0.0) FROM ${env}_sales_curated.orders) AS curated_rev,
        (SELECT coalesce(sum(revenue), 0.0) FROM ${env}_sales_consumption.daily_revenue) AS gold_rev,
        (SELECT count(*) FROM ${env}_sales_consumption.customer_ltv) AS ltv_rows,
        (SELECT count(DISTINCT customer_id) FROM ${env}_sales_consumption.customer_ltv) AS ltv_distinct,
        (SELECT coalesce(sum(total_revenue), 0.0) FROM ${env}_sales_consumption.customer_ltv) AS ltv_rev
)
SELECT 'no_duplicate_order_id', curated_cnt = distinct_orders FROM counts
UNION ALL
SELECT 'all_amounts_positive', non_pos_cnt = 0 FROM counts
UNION ALL
SELECT 'min_order_rows', curated_cnt >= ${min_orders} FROM counts
UNION ALL
SELECT 'quarantine_within_threshold',
       CASE WHEN curated_cnt + quar_cnt = 0 THEN false
            ELSE (100.0 * quar_cnt / (curated_cnt + quar_cnt)) <= ${max_quarantine_pct}
       END FROM counts
UNION ALL
SELECT 'daily_revenue_reconciles', abs(curated_rev - gold_rev) <= 1.0 FROM counts
UNION ALL
SELECT 'ltv_one_row_per_customer', ltv_rows = ltv_distinct AND ltv_rows > 0 FROM counts
UNION ALL
SELECT 'ltv_reconciles_to_orders', abs(curated_rev - ltv_rev) <= 1.0 FROM counts
