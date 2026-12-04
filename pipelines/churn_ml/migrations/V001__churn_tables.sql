CREATE SCHEMA IF NOT EXISTS ${env}_ml_curated WITH (location = 's3://${bucket}/ml/curated');
CREATE SCHEMA IF NOT EXISTS ${env}_ml_consumption WITH (location = 's3://${bucket}/ml/consumption');

CREATE TABLE IF NOT EXISTS ${env}_ml_consumption.churn_features (
    customer_id BIGINT,
    as_of_date DATE,
    region VARCHAR,
    segment VARCHAR,
    order_count BIGINT,
    total_spend DOUBLE,
    avg_order_value DOUBLE,
    days_since_last_order INTEGER,
    total_cases BIGINT,
    open_cases BIGINT,
    avg_resolution_hours DOUBLE,
    churn_label INTEGER
) WITH (format = 'PARQUET');

CREATE TABLE IF NOT EXISTS ${env}_ml_consumption.churn_scores (
    customer_id BIGINT,
    churn_prob DOUBLE,
    risk_tier VARCHAR,
    model_version VARCHAR,
    feature_snapshot_id BIGINT,
    scored_at TIMESTAMP(6) WITH TIME ZONE
) WITH (format = 'PARQUET');
