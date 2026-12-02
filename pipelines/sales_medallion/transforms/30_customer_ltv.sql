INSERT OVERWRITE ${env}_sales_consumption.customer_ltv
SELECT
    customer_id,
    count(*) AS order_count,
    round(sum(amount), 2) AS total_revenue,
    round(avg(amount), 2) AS avg_order_value,
    min(order_date) AS first_order_date,
    max(order_date) AS last_order_date
FROM ${env}_sales_curated.orders
GROUP BY customer_id;
