CREATE SCHEMA IF NOT EXISTS ${env}_sales_raw WITH (location = 's3://${bucket}/sales/raw');
CREATE SCHEMA IF NOT EXISTS ${env}_sales_curated WITH (location = 's3://${bucket}/sales/curated');
CREATE SCHEMA IF NOT EXISTS ${env}_sales_consumption WITH (location = 's3://${bucket}/sales/consumption');

CREATE TABLE IF NOT EXISTS ${env}_sales_raw.orders_events (
    order_id BIGINT,
    customer_id BIGINT,
    product_sku VARCHAR,
    amount DOUBLE,
    order_date DATE,
    status VARCHAR,
    ingested_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_sales_curated.orders (
    order_id BIGINT,
    customer_id BIGINT,
    product_sku VARCHAR,
    amount DOUBLE,
    order_date DATE,
    status VARCHAR,
    updated_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET', partitioning = ARRAY['month(order_date)']);

CREATE TABLE IF NOT EXISTS ${env}_sales_curated.orders_quarantine (
    order_id BIGINT,
    customer_id BIGINT,
    product_sku VARCHAR,
    amount DOUBLE,
    order_date DATE,
    status VARCHAR,
    reason VARCHAR,
    ingested_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_sales_consumption.daily_revenue (
    order_date DATE,
    status VARCHAR,
    order_count BIGINT,
    revenue DOUBLE
) WITH (format = 'PARQUET');
