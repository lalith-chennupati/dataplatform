-- Additive schema evolution: add consumer-aligned customer_ltv product without breaking V001 consumers.
CREATE TABLE IF NOT EXISTS ${env}_sales_consumption.customer_ltv (
    customer_id BIGINT,
    order_count BIGINT,
    total_revenue DOUBLE,
    avg_order_value DOUBLE,
    first_order_date DATE,
    last_order_date DATE
) WITH (format = 'PARQUET');
