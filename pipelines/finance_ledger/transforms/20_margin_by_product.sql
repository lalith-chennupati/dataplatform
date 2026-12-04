-- Cross-domain finance.margin_by_product joining curated GL journal with supply.inventory.
INSERT OVERWRITE ${env}_finance_consumption.margin_by_product
WITH gl_sku AS (
    SELECT
        period,
        product_sku,
        round(sum(CASE WHEN account_type = 'REVENUE' THEN credit - debit ELSE 0.0 END), 2) AS revenue,
        round(sum(CASE WHEN account_type = 'COGS' THEN debit - credit ELSE 0.0 END), 2) AS cogs
    FROM ${env}_finance_curated.gl_journal
    WHERE account_type IN ('REVENUE', 'COGS')
    GROUP BY period, product_sku
),
inv_sku AS (
    SELECT
        sku AS product_sku,
        sum(on_hand) AS inventory_on_hand,
        round(sum(on_hand * unit_cost), 2) AS inventory_value
    FROM ${env}_supply_curated.inventory
    GROUP BY sku
)
SELECT
    g.period,
    g.product_sku,
    g.revenue,
    g.cogs,
    round(g.revenue - g.cogs, 2) AS gross_margin,
    CASE WHEN g.revenue > 0 THEN round(100.0 * (g.revenue - g.cogs) / g.revenue, 2) ELSE 0.0 END AS margin_pct,
    coalesce(i.inventory_on_hand, 0) AS inventory_on_hand,
    coalesce(i.inventory_value, 0.0) AS inventory_value
FROM gl_sku g
LEFT JOIN inv_sku i ON g.product_sku = i.product_sku;
