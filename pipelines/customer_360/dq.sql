WITH metrics AS (
    SELECT
        (SELECT count(*) FROM ${env}_customer_curated.customer_master WHERE is_current = true) AS active_master,
        (SELECT count(DISTINCT customer_id) FROM ${env}_customer_curated.customer_master WHERE is_current = true) AS distinct_active,
        (SELECT count(*) FROM ${env}_customer_consumption.customer_360) AS c360_rows,
        (SELECT count(*) FROM information_schema.columns
         WHERE table_schema = '${env}_customer_consumption'
           AND table_name = 'customer_360'
           AND column_name IN ('email', 'name')) AS raw_pii_cols,
        (SELECT count(*) FROM ${env}_customer_curated.service_cases
         WHERE status = 'CLOSED' AND resolution_hours IS NULL) AS closed_missing_res,
        (SELECT coalesce(sum(revenue), 0.0) FROM ${env}_customer_consumption.revenue_by_region_month) AS region_rev,
        (SELECT coalesce(sum(revenue), 0.0) FROM ${env}_sales_consumption.daily_revenue) AS sales_rev
)
SELECT 'unique_active_customer_id', active_master = distinct_active AND active_master > 0 FROM metrics
UNION ALL
SELECT 'min_customers_present', active_master >= ${min_customers} FROM metrics
UNION ALL
SELECT 'customer_360_covers_master', c360_rows = active_master FROM metrics
UNION ALL
SELECT 'no_raw_pii_columns_in_customer_360', raw_pii_cols = 0 FROM metrics
UNION ALL
SELECT 'closed_cases_have_resolution_time', closed_missing_res = 0 FROM metrics
UNION ALL
SELECT 'revenue_by_region_reconciles_to_sales', abs(region_rev - sales_rev) <= 1.0 FROM metrics
