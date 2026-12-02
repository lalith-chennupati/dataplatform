"""Pipeline 2: Customer Federated Ingest (Postgres CRM via Trino), SCD Type 2 & PII Governance."""
from __future__ import annotations

import pathlib

from aidp_pipe.clients import run_spark_sql, trino_cursor, trino_query
from aidp_pipe.config import env_config, render_template

HERE = pathlib.Path(__file__).resolve().parent


def _ingest_crm_from_postgres(env: str, clear_injected: bool = False) -> int:
    """Federate CRM customers from PostgreSQL into raw, masking PII in masked environments (QA).

    Synthetic bad test rows injected by `seed --inject-bad` use negative customer_id values (< 0),
    strictly disjoint from real Postgres customer_id values (>= 0), so `run()` refreshes all live
    Postgres rows without duplicating high IDs or wiping injected test records.
    """
    e = env_config(env)
    cur = trino_cursor(user="admin")
    crm_raw = f"{env}_customer_raw.crm_snapshot"
    if clear_injected:
        trino_query(cur, f"DELETE FROM {crm_raw}")
    else:
        trino_query(cur, f"DELETE FROM {crm_raw} WHERE customer_id >= 0")

    if e["source_mode"] == "masked":
        select_sql = (
            "SELECT CAST(customer_id AS BIGINT), "
            "concat('Masked-', CAST(customer_id AS VARCHAR)), "
            "region, segment, "
            "CASE WHEN email IS NOT NULL AND email LIKE '%@%' "
            "THEN concat('masked-', substr(to_hex(sha256(to_utf8(lower(trim(email))))), 1, 12), '@example.invalid') "
            "ELSE 'invalid-email' END, "
            "current_timestamp "
            "FROM postgresql.crm.customers "
            "WHERE customer_id >= 0"
        )
    else:
        select_sql = (
            "SELECT CAST(customer_id AS BIGINT), name, region, segment, email, current_timestamp "
            "FROM postgresql.crm.customers "
            "WHERE customer_id >= 0"
        )

    trino_query(cur, f"INSERT INTO {crm_raw} {select_sql}")
    return int(trino_query(cur, f"SELECT count(*) FROM {crm_raw}")[0][0])


def seed(env: str, inject_bad: int = 0) -> None:
    cur = trino_cursor(user="admin")
    crm_raw = f"{env}_customer_raw.crm_snapshot"
    cases_raw = f"{env}_customer_raw.service_cases_raw"

    crm_cnt = _ingest_crm_from_postgres(env, clear_injected=True)

    if inject_bad > 0:
        trino_query(
            cur,
            f"INSERT INTO {crm_raw} "
            f"SELECT -CAST(i AS BIGINT), 'Bad User', NULL, 'SMB', 'not-an-email', current_timestamp "
            f"FROM UNNEST(sequence(1, {inject_bad})) AS t(i)",
        )

    # Seed realistic support cases aligned to customers 1..1000
    trino_query(cur, f"DELETE FROM {cases_raw}")
    trino_query(
        cur,
        f"INSERT INTO {cases_raw} "
        f"SELECT "
        f"  i AS case_id, "
        f"  1 + ((i * 7) % 1000) AS customer_id, "
        f"  element_at(ARRAY['Billing', 'Delivery', 'Technical', 'Account'], 1 + (i % 4)) AS category, "
        f"  element_at(ARRAY['P1', 'P2', 'P3'], 1 + (i % 3)) AS priority, "
        f"  CASE WHEN i % 5 = 0 THEN 'OPEN' ELSE 'CLOSED' END AS status, "
        f"  date_add('day', -cast(i % 120 AS integer), current_date) AS opened_date, "
        f"  CASE WHEN i % 5 = 0 THEN NULL ELSE CAST(2 + (i % 48) AS DOUBLE) END AS resolution_hours, "
        f"  current_timestamp AS ingested_at "
        f"FROM UNNEST(sequence(1, 600)) AS t(i)",
    )

    cases_cnt = trino_query(cur, f"SELECT count(*) FROM {cases_raw}")[0][0]
    mode = env_config(env)["source_mode"]
    print(f"{crm_raw}: federated {crm_cnt} CRM rows from postgresql.crm.customers (mode={mode})")
    print(f"{cases_raw}: seeded {cases_cnt} service cases")


def run(env: str) -> dict:
    # Refresh CRM snapshot from Postgres on every run so SCD Type 2 captures live CRM changes.
    _ingest_crm_from_postgres(env)
    sql_parts = [
        render_template(f.read_text(), env)
        for f in sorted((HERE / "transforms").glob("*.sql"))
    ]
    run_spark_sql(env, "\n".join(sql_parts))
    cur = trino_cursor(user=env_config(env)["service_account"])
    active = trino_query(
        cur, f"SELECT count(*) FROM {env}_customer_curated.customer_master WHERE is_current = true"
    )[0][0]
    c360 = trino_query(cur, f"SELECT count(*) FROM {env}_customer_consumption.customer_360")[0][0]
    return {"active_customers": int(active), "customer_360_rows": int(c360)}
