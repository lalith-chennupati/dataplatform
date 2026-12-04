"""Pipeline 1: Sales Batch/CDC Medallion & Quarantine (sales.orders, daily_revenue, customer_ltv)."""
from __future__ import annotations

import pathlib

from aidp_pipe.clients import run_spark_sql, trino_cursor, trino_query
from aidp_pipe.config import env_config, render_template

HERE = pathlib.Path(__file__).resolve().parent


def seed(env: str, inject_bad: int = 0) -> None:
    e = env_config(env)
    cur = trino_cursor(user="admin")
    raw = f"{env}_sales_raw.orders_events"

    if inject_bad > 0:
        trino_query(
            cur,
            f"INSERT INTO {raw} "
            f"SELECT coalesce((SELECT max(order_id) FROM {raw}), 0) + i, 1, 'SKU-001', -10.0, "
            f"current_date, 'O', current_timestamp "
            f"FROM UNNEST(sequence(1, {inject_bad})) AS t(i)",
        )
        print(f"{raw}: injected {inject_bad} negative-amount rows")
        return

    mode = e["source_mode"]
    # Source from Trino's built-in tpch.tiny.orders; map customer_id into 1..1000 to match Postgres CRM.
    if mode == "sample":
        src = (
            "SELECT orderkey, 1 + (custkey % 1000), "
            "concat('SKU-', lpad(cast(1 + (orderkey % 20) AS varchar), 3, '0')), "
            "round(totalprice / 100.0, 2), "
            "date_add('day', -cast(orderkey % 180 AS integer), current_date), "
            "orderstatus, current_timestamp "
            "FROM tpch.tiny.orders WHERE orderkey % 20 = 0"
        )
    elif mode == "masked":
        src = (
            "SELECT orderkey, "
            "1 + (abs(from_big_endian_64(xxhash64(to_big_endian_64(custkey)))) % 1000), "
            "concat('SKU-', lpad(cast(1 + (orderkey % 20) AS varchar), 3, '0')), "
            "round(totalprice / 100.0, 2), "
            "date_add('day', -cast(orderkey % 180 AS integer), current_date), "
            "orderstatus, current_timestamp "
            "FROM tpch.tiny.orders WHERE orderkey % 10 = 0"
        )
    else:
        src = (
            "SELECT orderkey, 1 + (custkey % 1000), "
            "concat('SKU-', lpad(cast(1 + (orderkey % 20) AS varchar), 3, '0')), "
            "round(totalprice / 100.0, 2), "
            "date_add('day', -cast(orderkey % 180 AS integer), current_date), "
            "orderstatus, current_timestamp "
            "FROM tpch.tiny.orders WHERE orderkey % 10 = 0"
        )

    trino_query(cur, f"DELETE FROM {raw}")
    trino_query(cur, f"INSERT INTO {raw} {src}")

    if mode == "sample":
        # Add late-arriving CDC updates (to test dedup) + 3 bad records (to test quarantine)
        trino_query(
            cur,
            f"INSERT INTO {raw} "
            f"SELECT order_id, customer_id, product_sku, round(amount + 5.0, 2), order_date, status, "
            f"ingested_at + INTERVAL '5' SECOND "
            f"FROM {raw} WHERE order_id % 400 = 0",
        )
        trino_query(
            cur,
            f"INSERT INTO {raw} VALUES "
            f"(-1, 1, 'SKU-001', -15.0, current_date, 'O', current_timestamp), "
            f"(-2, 2, 'SKU-002', 50.0, current_date + INTERVAL '30' DAY, 'O', current_timestamp), "
            f"(-3, 3, 'SKU-003', 25.0, current_date, 'X', current_timestamp)",
        )

    cnt = trino_query(cur, f"SELECT count(*) FROM {raw}")[0][0]
    print(f"{raw}: seeded {cnt} rows (mode={mode})")


def run(env: str) -> dict:
    sql_parts = [
        render_template(f.read_text(), env)
        for f in sorted((HERE / "transforms").glob("*.sql"))
    ]
    run_spark_sql(env, "\n".join(sql_parts))
    cur = trino_cursor(user=env_config(env)["service_account"])
    curated = trino_query(cur, f"SELECT count(*) FROM {env}_sales_curated.orders")[0][0]
    quar = trino_query(cur, f"SELECT count(*) FROM {env}_sales_curated.orders_quarantine")[0][0]
    return {"curated_orders": int(curated), "quarantined_orders": int(quar)}
