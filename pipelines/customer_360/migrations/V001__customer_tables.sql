CREATE SCHEMA IF NOT EXISTS ${env}_customer_raw WITH (location = 's3://${bucket}/customer/raw');
CREATE SCHEMA IF NOT EXISTS ${env}_customer_curated WITH (location = 's3://${bucket}/customer/curated');
CREATE SCHEMA IF NOT EXISTS ${env}_customer_consumption WITH (location = 's3://${bucket}/customer/consumption');

CREATE TABLE IF NOT EXISTS ${env}_customer_raw.crm_snapshot (
    customer_id BIGINT,
    name VARCHAR,
    region VARCHAR,
    segment VARCHAR,
    email VARCHAR,
    extracted_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_customer_raw.service_cases_raw (
    case_id BIGINT,
    customer_id BIGINT,
    category VARCHAR,
    priority VARCHAR,
    status VARCHAR,
    opened_date DATE,
    resolution_hours DOUBLE,
    ingested_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_customer_curated.customer_master (
    customer_id BIGINT,
    name_masked VARCHAR,
    email_hash VARCHAR,
    region VARCHAR,
    segment VARCHAR,
    record_hash VARCHAR,
    effective_from TIMESTAMP(6) WITH TIME ZONE,
    effective_to TIMESTAMP(6) WITH TIME ZONE,
    is_current BOOLEAN
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_customer_curated.service_cases (
    case_id BIGINT,
    customer_id BIGINT,
    category VARCHAR,
    priority VARCHAR,
    status VARCHAR,
    opened_date DATE,
    resolution_hours DOUBLE,
    updated_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_customer_consumption.customer_360 (
    customer_id BIGINT,
    email_hash VARCHAR,
    region VARCHAR,
    segment VARCHAR,
    total_orders BIGINT,
    total_spend DOUBLE,
    last_order_date DATE,
    total_cases BIGINT,
    open_cases BIGINT,
    avg_resolution_hours DOUBLE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_customer_consumption.revenue_by_region_month (
    order_month DATE,
    region VARCHAR,
    order_count BIGINT,
    revenue DOUBLE
) WITH (format = 'PARQUET');
