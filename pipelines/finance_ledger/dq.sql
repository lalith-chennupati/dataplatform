WITH journal_check AS (
    SELECT
        count(*) AS total_journals,
        sum(CASE WHEN abs(sum_debit - sum_credit) > 0.01 THEN 1 ELSE 0 END) AS unbalanced_journals
    FROM (
        SELECT journal_id, sum(debit) AS sum_debit, sum(credit) AS sum_credit
        FROM ${env}_finance_curated.gl_journal
        GROUP BY journal_id
    )
),
metrics AS (
    SELECT
        (SELECT total_journals FROM journal_check) AS total_journals,
        (SELECT unbalanced_journals FROM journal_check) AS unbalanced_journals,
        (SELECT count(*) FROM ${env}_finance_curated.gl_journal WHERE debit < 0 OR credit < 0) AS neg_lines,
        (SELECT count(*) FROM ${env}_finance_curated.gl_journal) AS curated_lines,
        (SELECT count(*) FROM ${env}_finance_curated.gl_journal_quarantine) AS quar_lines,
        (SELECT coalesce(sum(CASE WHEN account_type = 'REVENUE' THEN credit - debit ELSE 0.0 END), 0.0)
         FROM ${env}_finance_curated.gl_journal) AS gl_rev,
        (SELECT coalesce(sum(CASE WHEN account_type = 'COGS' THEN debit - credit ELSE 0.0 END), 0.0)
         FROM ${env}_finance_curated.gl_journal) AS gl_cogs,
        (SELECT coalesce(sum(revenue), 0.0) FROM ${env}_finance_consumption.margin_by_product) AS margin_rev,
        (SELECT coalesce(sum(cogs), 0.0) FROM ${env}_finance_consumption.margin_by_product) AS margin_cogs,
        (SELECT count(*) FROM ${env}_finance_consumption.margin_by_product WHERE inventory_on_hand > 0) AS joined_inv_rows
)
SELECT 'all_journals_balanced', unbalanced_journals = 0 AND total_journals > 0 FROM metrics
UNION ALL
SELECT 'no_negative_debit_or_credit', neg_lines = 0 FROM metrics
UNION ALL
SELECT 'margin_reconciles_to_gl_revenue', abs(gl_rev - margin_rev) <= 0.05 FROM metrics
UNION ALL
SELECT 'margin_reconciles_to_gl_cogs', abs(gl_cogs - margin_cogs) <= 0.05 FROM metrics
UNION ALL
SELECT 'margin_joined_with_supply_inventory', joined_inv_rows > 0 FROM metrics
UNION ALL
SELECT 'quarantine_within_threshold',
       CASE WHEN curated_lines + quar_lines = 0 THEN false
            ELSE (100.0 * quar_lines / (curated_lines + quar_lines)) <= ${max_quarantine_pct}
       END FROM metrics
