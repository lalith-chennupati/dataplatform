INSERT OVERWRITE ${env}_sales_consumption.daily_revenue
SELECT
    order_date,
    status,
    count(*) AS order_count,
    round(sum(amount), 2) AS revenue
FROM ${env}_sales_curated.orders
GROUP BY order_date, status;
