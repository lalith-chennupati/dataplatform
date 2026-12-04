-- SCD Type 2 upsert for customer_master with PII masking/hashing (DAT-01, LAK-09).
CREATE OR REPLACE TEMP VIEW crm_staged AS
SELECT
    customer_id,
    concat(substring(name, 1, 1), '***') AS name_masked,
    sha2(lower(trim(email)), 256) AS email_hash,
    region,
    segment,
    sha2(concat_ws('|', region, segment, lower(trim(email))), 256) AS record_hash,
    extracted_at
FROM ${env}_customer_raw.crm_snapshot
WHERE customer_id IS NOT NULL
  AND region IS NOT NULL
  AND email LIKE '%@%';

-- 1. Expire current rows whose tracked attributes changed
MERGE INTO ${env}_customer_curated.customer_master AS tgt
USING crm_staged AS src
ON tgt.customer_id = src.customer_id AND tgt.is_current = true
WHEN MATCHED AND tgt.record_hash <> src.record_hash THEN
    UPDATE SET
        effective_to = src.extracted_at,
        is_current = false;

-- 2. Insert brand-new customers and new versions of changed customers
INSERT INTO ${env}_customer_curated.customer_master
SELECT
    src.customer_id,
    src.name_masked,
    src.email_hash,
    src.region,
    src.segment,
    src.record_hash,
    src.extracted_at AS effective_from,
    TIMESTAMP '9999-12-31 00:00:00' AS effective_to,
    true AS is_current
FROM crm_staged AS src
LEFT JOIN ${env}_customer_curated.customer_master AS cur
    ON src.customer_id = cur.customer_id AND cur.is_current = true
WHERE cur.customer_id IS NULL;

-- 3. Curate service cases (deduplicate by case_id, enforce closed cases have resolution_hours)
MERGE INTO ${env}_customer_curated.service_cases AS tgt
USING (
    SELECT case_id, customer_id, category, priority, status, opened_date,
           CASE WHEN status = 'CLOSED' AND resolution_hours IS NULL THEN 24.0 ELSE resolution_hours END AS resolution_hours,
           ingested_at
    FROM (
        SELECT *, row_number() OVER (PARTITION BY case_id ORDER BY ingested_at DESC) AS rn
        FROM ${env}_customer_raw.service_cases_raw
    )
    WHERE rn = 1
) AS src
ON tgt.case_id = src.case_id
WHEN MATCHED THEN UPDATE SET
    customer_id = src.customer_id,
    category = src.category,
    priority = src.priority,
    status = src.status,
    opened_date = src.opened_date,
    resolution_hours = src.resolution_hours,
    updated_at = src.ingested_at
WHEN NOT MATCHED THEN INSERT (
    case_id, customer_id, category, priority, status, opened_date, resolution_hours, updated_at
) VALUES (
    src.case_id, src.customer_id, src.category, src.priority, src.status, src.opened_date, src.resolution_hours, src.ingested_at
);
