-- Deduplicate raw CDC order events by order_id (latest ingested_at wins), quarantine invalid rows,
-- and upsert valid records into Iceberg curated.orders via MERGE INTO.
CREATE OR REPLACE TEMP VIEW latest_orders AS
SELECT order_id, customer_id, product_sku, amount, order_date, status, ingested_at
FROM (
    SELECT *,
           row_number() OVER (PARTITION BY order_id ORDER BY ingested_at DESC) AS rn
    FROM ${env}_sales_raw.orders_events
)
WHERE rn = 1;

INSERT OVERWRITE ${env}_sales_curated.orders_quarantine
SELECT
    order_id,
    customer_id,
    product_sku,
    amount,
    order_date,
    status,
    CASE
        WHEN amount IS NULL OR amount <= 0 THEN 'non_positive_amount'
        WHEN order_date IS NULL OR order_date > current_date() THEN 'future_order_date'
        WHEN status NOT IN ('O', 'F', 'P') THEN 'invalid_status'
        ELSE 'unknown'
    END AS reason,
    ingested_at
FROM latest_orders
WHERE amount IS NULL
   OR amount <= 0
   OR order_date IS NULL
   OR order_date > current_date()
   OR status NOT IN ('O', 'F', 'P');

MERGE INTO ${env}_sales_curated.orders AS tgt
USING (
    SELECT order_id, customer_id, product_sku, amount, order_date, status, ingested_at
    FROM latest_orders
    WHERE amount > 0
      AND order_date <= current_date()
      AND status IN ('O', 'F', 'P')
) AS src
ON tgt.order_id = src.order_id
WHEN MATCHED THEN UPDATE SET
    customer_id = src.customer_id,
    product_sku = src.product_sku,
    amount      = src.amount,
    order_date  = src.order_date,
    status      = src.status,
    updated_at  = src.ingested_at
WHEN NOT MATCHED THEN INSERT (
    order_id, customer_id, product_sku, amount, order_date, status, updated_at
) VALUES (
    src.order_id, src.customer_id, src.product_sku, src.amount, src.order_date, src.status, src.ingested_at
);
