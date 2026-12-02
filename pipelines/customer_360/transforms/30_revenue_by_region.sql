-- Cross-domain finance.revenue_by_region_month consumer-aligned product.
INSERT OVERWRITE ${env}_customer_consumption.revenue_by_region_month
SELECT
    CAST(date_trunc('month', o.order_date) AS DATE) AS order_month,
    coalesce(cm.region, 'UNKNOWN') AS region,
    count(*) AS order_count,
    round(sum(o.amount), 2) AS revenue
FROM ${env}_sales_curated.orders o
LEFT JOIN ${env}_customer_curated.customer_master cm
    ON o.customer_id = cm.customer_id AND cm.is_current = true
GROUP BY CAST(date_trunc('month', o.order_date) AS DATE), coalesce(cm.region, 'UNKNOWN');
