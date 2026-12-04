-- Validate double-entry balance (debits == credits per journal) and enforce closed-period immutability.
CREATE OR REPLACE TEMP VIEW journal_balance AS
SELECT
    journal_id,
    round(sum(coalesce(debit, 0.0)), 2) AS total_debit,
    round(sum(coalesce(credit, 0.0)), 2) AS total_credit,
    abs(sum(coalesce(debit, 0.0)) - sum(coalesce(credit, 0.0))) <= 0.01 AS is_balanced
FROM ${env}_finance_raw.gl_journal_raw
GROUP BY journal_id;

CREATE OR REPLACE TEMP VIEW existing_closed_periods AS
SELECT DISTINCT g.period
FROM ${env}_finance_curated.gl_journal g
JOIN ${env}_finance_raw.accounting_periods p ON g.period = p.period
WHERE p.status = 'CLOSED';

CREATE OR REPLACE TEMP VIEW classified_lines AS
SELECT
    r.*,
    (ecp_src.period IS NOT NULL OR ecp_tgt.period IS NOT NULL) AS period_locked,
    CASE
        WHEN r.debit < 0 OR r.credit < 0 THEN 'negative_amount'
        WHEN NOT jb.is_balanced THEN 'unbalanced_journal'
        WHEN ecp_tgt.period IS NOT NULL
             AND (tgt.period <> r.period OR tgt.debit <> r.debit OR tgt.credit <> r.credit
                  OR tgt.account_code <> r.account_code OR tgt.product_sku <> r.product_sku)
             THEN 'closed_period_mutation'
        WHEN ecp_src.period IS NOT NULL AND tgt.journal_id IS NULL THEN 'closed_period_new_entry'
        WHEN ecp_src.period IS NOT NULL
             AND (tgt.debit <> r.debit OR tgt.credit <> r.credit) THEN 'closed_period_mutation'
        ELSE NULL
    END AS quarantine_reason
FROM ${env}_finance_raw.gl_journal_raw r
JOIN journal_balance jb ON r.journal_id = jb.journal_id
LEFT JOIN existing_closed_periods ecp_src ON r.period = ecp_src.period
LEFT JOIN ${env}_finance_curated.gl_journal tgt
    ON r.journal_id = tgt.journal_id AND r.line_no = tgt.line_no
LEFT JOIN existing_closed_periods ecp_tgt ON tgt.period = ecp_tgt.period;

INSERT OVERWRITE ${env}_finance_curated.gl_journal_quarantine
SELECT
    journal_id, line_no, period, account_code, account_type,
    product_sku, debit, credit, quarantine_reason AS reason, posted_at
FROM classified_lines
WHERE quarantine_reason IS NOT NULL;

MERGE INTO ${env}_finance_curated.gl_journal AS tgt
USING (
    SELECT journal_id, line_no, period, account_code, account_type,
           product_sku, debit, credit, posted_at, period_locked
    FROM classified_lines
    WHERE quarantine_reason IS NULL
) AS src
ON tgt.journal_id = src.journal_id AND tgt.line_no = src.line_no
WHEN MATCHED AND NOT src.period_locked THEN UPDATE SET
    account_code = src.account_code,
    account_type = src.account_type,
    product_sku = src.product_sku,
    debit = src.debit,
    credit = src.credit,
    posted_at = src.posted_at
WHEN NOT MATCHED THEN INSERT (
    journal_id, line_no, period, account_code, account_type,
    product_sku, debit, credit, posted_at
) VALUES (
    src.journal_id, src.line_no, src.period, src.account_code, src.account_type,
    src.product_sku, src.debit, src.credit, src.posted_at
);
