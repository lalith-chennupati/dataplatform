CREATE SCHEMA IF NOT EXISTS ${env}_supply_raw WITH (location = 's3://${bucket}/supply/raw');
CREATE SCHEMA IF NOT EXISTS ${env}_supply_curated WITH (location = 's3://${bucket}/supply/curated');
CREATE SCHEMA IF NOT EXISTS ${env}_supply_consumption WITH (location = 's3://${bucket}/supply/consumption');

CREATE TABLE IF NOT EXISTS ${env}_supply_raw.inventory_raw (
    sku VARCHAR,
    warehouse_id VARCHAR,
    on_hand BIGINT,
    allocated BIGINT,
    unit_cost DOUBLE,
    snapshot_ts TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_supply_curated.shipments (
    event_id VARCHAR,
    shipment_id VARCHAR,
    order_id BIGINT,
    carrier VARCHAR,
    status VARCHAR,
    origin_warehouse VARCHAR,
    event_time TIMESTAMP(6) WITH TIME ZONE,
    ingested_at TIMESTAMP(6) WITH TIME ZONE,
    is_late BOOLEAN
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_supply_curated.shipments_quarantine (
    event_id VARCHAR,
    shipment_id VARCHAR,
    order_id BIGINT,
    carrier VARCHAR,
    status VARCHAR,
    event_time TIMESTAMP(6) WITH TIME ZONE,
    reason VARCHAR,
    ingested_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_supply_curated.inventory (
    sku VARCHAR,
    warehouse_id VARCHAR,
    on_hand BIGINT,
    allocated BIGINT,
    available BIGINT,
    unit_cost DOUBLE,
    snapshot_ts TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_supply_consumption.shipment_sla_metrics (
    carrier VARCHAR,
    status VARCHAR,
    shipment_count BIGINT,
    late_event_count BIGINT,
    late_event_pct DOUBLE
) WITH (format = 'PARQUET');
