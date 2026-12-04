-- Sample FDL staging dataset across raw, curated (with PII), and consumption layers.
CREATE SCHEMA IF NOT EXISTS iceberg.staging_fdl_raw;
CREATE SCHEMA IF NOT EXISTS iceberg.staging_fdl_curated;
CREATE SCHEMA IF NOT EXISTS iceberg.staging_fdl_consumption;

DROP TABLE IF EXISTS iceberg.staging_fdl_raw.transactions_raw;
CREATE TABLE iceberg.staging_fdl_raw.transactions_raw (
    txn_id BIGINT,
    account_id BIGINT,
    amount DOUBLE,
    currency VARCHAR,
    txn_date DATE
);
INSERT INTO iceberg.staging_fdl_raw.transactions_raw VALUES
    (1001, 101, 250.00, 'USD', DATE '2026-12-01'),
    (1002, 102, 1490.50, 'USD', DATE '2026-12-01'),
    (1003, 101, 89.99, 'USD', DATE '2026-12-02');

DROP TABLE IF EXISTS iceberg.staging_fdl_curated.accounts;
CREATE TABLE iceberg.staging_fdl_curated.accounts (
    account_id BIGINT,
    customer_name VARCHAR,
    email VARCHAR,
    ssn_last4 VARCHAR,
    tier VARCHAR
);
INSERT INTO iceberg.staging_fdl_curated.accounts VALUES
    (101, 'Jordan Rivera', 'jordan.rivera@example.com', '4821', 'Enterprise'),
    (102, 'Priya Nair', 'priya.nair@example.com', '9034', 'Mid-Market');

DROP TABLE IF EXISTS iceberg.staging_fdl_consumption.daily_summary;
CREATE TABLE iceberg.staging_fdl_consumption.daily_summary (
    txn_date DATE,
    tier VARCHAR,
    txn_count BIGINT,
    total_amount DOUBLE
);
INSERT INTO iceberg.staging_fdl_consumption.daily_summary VALUES
    (DATE '2026-12-01', 'Enterprise', 1, 250.00),
    (DATE '2026-12-01', 'Mid-Market', 1, 1490.50),
    (DATE '2026-12-02', 'Enterprise', 1, 89.99);
