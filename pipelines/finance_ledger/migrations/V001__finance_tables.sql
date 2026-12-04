CREATE SCHEMA IF NOT EXISTS ${env}_finance_raw WITH (location = 's3://${bucket}/finance/raw');
CREATE SCHEMA IF NOT EXISTS ${env}_finance_curated WITH (location = 's3://${bucket}/finance/curated');
CREATE SCHEMA IF NOT EXISTS ${env}_finance_consumption WITH (location = 's3://${bucket}/finance/consumption');

CREATE TABLE IF NOT EXISTS ${env}_finance_raw.accounting_periods (
    period VARCHAR,
    status VARCHAR,
    closed_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_finance_raw.gl_journal_raw (
    journal_id VARCHAR,
    line_no INTEGER,
    period VARCHAR,
    account_code VARCHAR,
    account_type VARCHAR,
    product_sku VARCHAR,
    debit DOUBLE,
    credit DOUBLE,
    posted_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_finance_curated.gl_journal (
    journal_id VARCHAR,
    line_no INTEGER,
    period VARCHAR,
    account_code VARCHAR,
    account_type VARCHAR,
    product_sku VARCHAR,
    debit DOUBLE,
    credit DOUBLE,
    posted_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET', partitioning = ARRAY['period']);

CREATE TABLE IF NOT EXISTS ${env}_finance_curated.gl_journal_quarantine (
    journal_id VARCHAR,
    line_no INTEGER,
    period VARCHAR,
    account_code VARCHAR,
    account_type VARCHAR,
    product_sku VARCHAR,
    debit DOUBLE,
    credit DOUBLE,
    reason VARCHAR,
    posted_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_finance_consumption.margin_by_product (
    period VARCHAR,
    product_sku VARCHAR,
    revenue DOUBLE,
    cogs DOUBLE,
    gross_margin DOUBLE,
    margin_pct DOUBLE,
    inventory_on_hand BIGINT,
    inventory_value DOUBLE
) WITH (format = 'PARQUET');
