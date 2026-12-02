-- Cross-domain Customer 360 consumption product (zero raw PII columns).
INSERT OVERWRITE ${env}_customer_consumption.customer_360
WITH order_agg AS (
    SELECT
        customer_id,
        count(*) AS total_orders,
        round(sum(amount), 2) AS total_spend,
        max(order_date) AS last_order_date
    FROM ${env}_sales_curated.orders
    GROUP BY customer_id
),
case_agg AS (
    SELECT
        customer_id,
        count(*) AS total_cases,
        sum(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) AS open_cases,
        round(avg(resolution_hours), 2) AS avg_resolution_hours
    FROM ${env}_customer_curated.service_cases
    GROUP BY customer_id
)
SELECT
    cm.customer_id,
    cm.email_hash,
    cm.region,
    cm.segment,
    coalesce(o.total_orders, 0) AS total_orders,
    coalesce(o.total_spend, 0.0) AS total_spend,
    o.last_order_date,
    coalesce(c.total_cases, 0) AS total_cases,
    coalesce(c.open_cases, 0) AS open_cases,
    coalesce(c.avg_resolution_hours, 0.0) AS avg_resolution_hours
FROM ${env}_customer_curated.customer_master cm
LEFT JOIN order_agg o ON cm.customer_id = o.customer_id
LEFT JOIN case_agg c ON cm.customer_id = c.customer_id
WHERE cm.is_current = true;
