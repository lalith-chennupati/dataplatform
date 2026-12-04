-- Point-in-time feature table for churn training and scoring (LAK-10, DAT-07).
INSERT OVERWRITE ${env}_ml_consumption.churn_features
SELECT
    c.customer_id,
    current_date() AS as_of_date,
    c.region,
    c.segment,
    coalesce(ltv.order_count, 0) AS order_count,
    coalesce(ltv.total_revenue, 0.0) AS total_spend,
    coalesce(ltv.avg_order_value, 0.0) AS avg_order_value,
    CAST(coalesce(datediff(current_date(), ltv.last_order_date), 180) AS INT) AS days_since_last_order,
    c.total_cases,
    c.open_cases,
    c.avg_resolution_hours,
    CASE
        WHEN (
            (CASE WHEN coalesce(datediff(current_date(), ltv.last_order_date), 180) > 90 THEN 2 ELSE 0 END)
            + (CASE WHEN c.open_cases >= 1 THEN 2 ELSE 0 END)
            + (CASE WHEN coalesce(ltv.order_count, 0) <= 1 THEN 1 ELSE 0 END)
            + (CASE WHEN c.avg_resolution_hours > 30 THEN 1 ELSE 0 END)
        ) >= 3 THEN 1
        ELSE 0
    END AS churn_label
FROM ${env}_customer_consumption.customer_360 c
LEFT JOIN ${env}_sales_consumption.customer_ltv ltv
    ON c.customer_id = ltv.customer_id;
