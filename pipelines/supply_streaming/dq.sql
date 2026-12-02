WITH metrics AS (
    SELECT
        (SELECT count(*) FROM ${env}_supply_curated.shipments) AS ship_cnt,
        (SELECT count(DISTINCT event_id) FROM ${env}_supply_curated.shipments) AS ship_distinct,
        (SELECT count(*) FROM ${env}_supply_curated.shipments
         WHERE event_time > current_timestamp + INTERVAL '5' MINUTE) AS future_cnt,
        (SELECT count(*) FROM ${env}_supply_curated.shipments WHERE is_late) AS late_cnt,
        (SELECT count(*) FROM ${env}_supply_curated.inventory) AS inv_cnt,
        (SELECT count(*) FROM ${env}_supply_curated.inventory WHERE on_hand < 0) AS neg_inv_cnt,
        (SELECT count(DISTINCT warehouse_id) FROM ${env}_supply_curated.inventory) AS active_warehouses
)
SELECT 'unique_shipment_event_id', ship_cnt = ship_distinct AND ship_cnt > 0 FROM metrics
UNION ALL
SELECT 'no_future_event_time', future_cnt = 0 FROM metrics
UNION ALL
SELECT 'late_events_within_threshold',
       CASE WHEN ship_cnt = 0 THEN false
            ELSE (100.0 * late_cnt / ship_cnt) <= ${max_late_event_pct}
       END FROM metrics
UNION ALL
SELECT 'inventory_non_negative', neg_inv_cnt = 0 AND inv_cnt > 0 FROM metrics
UNION ALL
SELECT 'all_warehouses_reported', active_warehouses >= 4 FROM metrics
